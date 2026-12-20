"""Business rules for PhotoDesk Pro.

Every mutation runs inside a BEGIN IMMEDIATE transaction and every
conflict/state check runs inside that same transaction, so two
concurrent writers cannot both pass a double-booking check. Money is
integer cents; a booking/order/gift-card/pack has one currency and
reports never sum across currencies.
"""
from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


def _clean_updates(values, allowed):
    unknown = set(values) - set(allowed)
    if unknown:
        raise ValidationError(
            f"unknown field(s): {', '.join(sorted(unknown))}", "FIELD")
    return {k: v for k, v in values.items() if v is not None}


# Assignment statuses that occupy the person / are owed for live work.
STAFF_ACTIVE_STATUSES = ("assigned", "confirmed", "completed")

# Settings key holding the highest invoice number ever issued. It is
# an internal setting (never user-editable); the counter only ever
# moves forward so invoice numbers are never reused.
INVOICE_COUNTER_KEY = "invoice_counter"


def _is_double_counted_payment(row):
    """True for payments that settle a booking with money that was
    already counted when it was first collected:

    - gift-card redemption (kind ``gift-card`` with a booking): the
      sale payment (no booking) was the real collected money.

    Invoice payments are real collected money and count; the invoice
    flow offsets unpaid schedule rows (and rejects a recorded payment
    on a fully paid booking) so the same money is never counted
    twice. Booking balances still count redemptions toward what the
    client owes; only collected-revenue aggregations (lifetime
    value, payroll commission, reports) exclude them.
    """
    if row.get("booking_id") is None:
        return False
    return row.get("kind") == "gift-card"


class PhotoService:
    def __init__(self, db_path="photodesk.db", clock=None):
        self.store = Store(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def close(self):
        self.store.close()

    # -- time / settings -------------------------------------------------
    def now(self):
        current = self._clock()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return current.astimezone(timezone.utc)

    def studio_tz(self):
        name = self.store.settings().get("timezone", "")
        if name:
            try:
                return ZoneInfo(name)
            except Exception:
                return timezone.utc
        return datetime.now().astimezone().tzinfo or timezone.utc

    def today(self):
        """Studio-local today (configurable IANA timezone), never UTC."""
        return self.now().astimezone(self.studio_tz()).date()

    def _stamp(self):
        return self.now().isoformat()

    def settings(self):
        return self.store.settings()

    def update_settings(self, **values):
        for key in values:
            if key in d.INTERNAL_SETTING_KEYS:
                raise ValidationError(f"{key} cannot be set directly",
                                      "SETTING")
        cleaned = d.validate_settings(values)
        with self.store.transaction():
            for key, value in cleaned.items():
                self.store.set_setting(key, value)
        return self.settings()

    def _setting_int(self, key):
        try:
            return int(self.settings().get(key, "0"))
        except ValueError:
            return 0

    # -- clients ---------------------------------------------------------
    def add_client(self, name, email="", phone="", client_type="family",
                   source="other", notes="", allergies="", has_pet=False,
                   is_minor=False, guardian_name="",
                   guardian_consent=False, model_release="pending",
                   lead_status="lead", next_followup_date=""):
        values = {
            "name": d.require_text(name, "name", 200),
            "email": d.optional_email(email),
            "phone": d.optional_phone(phone),
            "client_type": d.require_choice(client_type, "client_type",
                                            d.CLIENT_TYPES),
            "source": d.require_choice(source, "source", d.CLIENT_SOURCES),
            "notes": d.optional_text(notes, "notes"),
            "allergies": d.optional_text(allergies, "allergies", 500),
            "has_pet": d.require_bool(has_pet, "has_pet"),
            "is_minor": d.require_bool(is_minor, "is_minor"),
            "guardian_name": d.optional_text(guardian_name,
                                             "guardian_name", 200),
            "guardian_consent": d.require_bool(guardian_consent,
                                               "guardian_consent"),
            "model_release": d.require_choice(model_release,
                                              "model_release",
                                              d.MODEL_RELEASE_STATUSES),
            "lead_status": d.require_choice(lead_status, "lead_status",
                                            d.LEAD_STATUSES),
            "next_followup_date": d.date_str(
                next_followup_date, "next_followup_date", required=False),
            "active": 1, "created_at": self._stamp(),
        }
        if values["is_minor"] and not values["guardian_name"]:
            raise ValidationError(
                "a minor client needs a guardian_name", "GUARDIAN")
        if values["guardian_consent"] and not values["guardian_name"]:
            raise ValidationError(
                "guardian_consent needs a guardian_name", "GUARDIAN")
        with self.store.transaction():
            row_id = self.store.insert("clients", values)
            return self.store.require("clients", row_id, "client")

    def get_client(self, client_id):
        return self.store.require("clients", client_id, "client")

    def list_clients(self, include_inactive=False, client_type=None,
                     lead_status=None):
        where, params = [], []
        if not include_inactive:
            where.append("active = 1")
        if client_type:
            d.require_choice(client_type, "client_type", d.CLIENT_TYPES)
            where.append("client_type = ?")
            params.append(client_type)
        if lead_status:
            d.require_choice(lead_status, "lead_status", d.LEAD_STATUSES)
            where.append("lead_status = ?")
            params.append(lead_status)
        return self.store.all("clients", " AND ".join(where), params,
                              order="name, id")

    def update_client(self, client_id, **values):
        allowed = ("name", "email", "phone", "client_type", "source",
                   "notes", "allergies", "has_pet", "is_minor",
                   "guardian_name", "guardian_consent", "model_release",
                   "lead_status", "next_followup_date", "active")
        updates = _clean_updates(values, allowed)
        with self.store.transaction():
            row = self.get_client(client_id)
            cleaned = {}
            for key, value in updates.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, key, 200)
                elif key == "email":
                    cleaned[key] = d.optional_email(value)
                elif key == "phone":
                    cleaned[key] = d.optional_phone(value)
                elif key == "client_type":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.CLIENT_TYPES)
                elif key == "source":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.CLIENT_SOURCES)
                elif key == "model_release":
                    cleaned[key] = d.require_choice(
                        value, key, d.MODEL_RELEASE_STATUSES)
                elif key == "lead_status":
                    # The lead pipeline is guarded; a plain edit must
                    # not skip stages. Same value is a harmless no-op.
                    value = d.require_choice(value, key, d.LEAD_STATUSES)
                    if value != row["lead_status"]:
                        raise ConflictError(
                            "lead_status moves through the guarded "
                            "pipeline; use set_lead_status", "PIPELINE")
                    continue
                elif key == "next_followup_date":
                    cleaned[key] = d.date_str(value, key, required=False)
                elif key in ("has_pet", "is_minor", "guardian_consent",
                             "active"):
                    cleaned[key] = d.require_bool(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key, 2000)
            merged = {**row, **cleaned}
            if merged["is_minor"] and not merged["guardian_name"]:
                raise ValidationError(
                    "a minor client needs a guardian_name", "GUARDIAN")
            self.store.update("clients", client_id, cleaned)
            return self.get_client(client_id)

    def deactivate_client(self, client_id):
        return self.update_client(client_id, active=False)

    def set_lead_status(self, client_id, status, next_followup_date=None):
        """Move a client through the guarded lead pipeline."""
        d.require_choice(status, "lead_status", d.LEAD_STATUSES)
        with self.store.transaction():
            row = self.get_client(client_id)
            if status != row["lead_status"] and status not in \
                    d.LEAD_TRANSITIONS.get(row["lead_status"], ()):
                raise ConflictError(
                    f"lead cannot move {row['lead_status']} -> {status}",
                    "PIPELINE")
            updates = {"lead_status": status}
            if next_followup_date is not None:
                updates["next_followup_date"] = d.date_str(
                    next_followup_date, "next_followup_date",
                    required=False)
            if status in ("client", "lost"):
                updates["next_followup_date"] = ""
            self.store.update("clients", client_id, updates)
            return self.get_client(client_id)

    def leads_due_followup(self, on_date=None):
        """Open leads whose follow-up date has arrived."""
        when = (d.parse_date(on_date, required=False)
                or self.today()).isoformat()
        return self.store.all(
            "clients",
            "active = 1 AND lead_status NOT IN ('client', 'lost') "
            "AND next_followup_date != '' AND next_followup_date <= ?",
            (when,), order="next_followup_date, id")

    def delete_client(self, client_id):
        with self.store.transaction():
            self.get_client(client_id)
            self.store.delete("clients", client_id)
        return {"deleted": client_id}

    def client_lifetime_value(self, client_id):
        """Collected minus refunds, grouped by currency (never summed)."""
        self.get_client(client_id)
        rows = self.store.query(
            "SELECT currency, kind, booking_id, invoice_id, "
            "amount_cents FROM payments WHERE client_id = ? "
            "AND status = 'paid'", (client_id,))
        by_currency = {}
        for row in rows:
            if _is_double_counted_payment(row):
                continue
            entry = by_currency.setdefault(
                row["currency"], {"collected_cents": 0,
                                  "refunded_cents": 0, "net_cents": 0})
            if row["kind"] == "refund":
                entry["refunded_cents"] += row["amount_cents"] or 0
            else:
                entry["collected_cents"] += row["amount_cents"] or 0
        for entry in by_currency.values():
            entry["net_cents"] = (entry["collected_cents"]
                                  - entry["refunded_cents"])
        bookings = self.store.scalar(
            "SELECT COUNT(*) FROM bookings WHERE client_id = ? "
            "AND status NOT IN ('cancelled', 'inquiry')", (client_id,))
        return {"client_id": client_id, "bookings": bookings or 0,
                "by_currency": by_currency}

    # -- photographers ---------------------------------------------------
    def add_photographer(self, name, email="", phone="", specialties="",
                         work_start="09:00", work_end="18:00",
                         work_days="0,1,2,3,4", commission_bps=0,
                         license_expires_on="", insurance_expires_on="",
                         notes=""):
        start = (d.parse_time_of_day(work_start, "work_start")
                 if isinstance(work_start, str)
                 else d.require_int(work_start, "work_start", 0, 1439))
        end = (d.parse_time_of_day(work_end, "work_end")
               if isinstance(work_end, str)
               else d.require_int(work_end, "work_end", 1, 1440))
        if end <= start:
            raise ValidationError("work_end must be after work_start",
                                  "RANGE")
        values = {
            "name": d.require_text(name, "name", 200),
            "email": d.optional_email(email),
            "phone": d.optional_phone(phone),
            "specialties": d.optional_text(specialties, "specialties",
                                           500),
            "work_start_min": start, "work_end_min": end,
            "work_days": d.validate_work_days(work_days),
            "commission_bps": d.require_int(commission_bps,
                                            "commission_bps", 0, 10000),
            "license_expires_on": d.date_str(license_expires_on,
                                             "license_expires_on",
                                             required=False),
            "insurance_expires_on": d.date_str(insurance_expires_on,
                                               "insurance_expires_on",
                                               required=False),
            "notes": d.optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("photographers", values)
            return self.store.require("photographers", row_id,
                                      "photographer")

    def get_photographer(self, photographer_id):
        return self.store.require("photographers", photographer_id,
                                  "photographer")

    def list_photographers(self, include_inactive=False):
        where = "" if include_inactive else "active = 1"
        return self.store.all("photographers", where, order="name, id")

    def update_photographer(self, photographer_id, **values):
        allowed = ("name", "email", "phone", "specialties", "work_start",
                   "work_end", "work_days", "commission_bps",
                   "license_expires_on", "insurance_expires_on", "notes",
                   "active")
        updates = _clean_updates(values, allowed)
        with self.store.transaction():
            row = self.get_photographer(photographer_id)
            cleaned = {}
            for key, value in updates.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, key, 200)
                elif key == "email":
                    cleaned[key] = d.optional_email(value)
                elif key == "phone":
                    cleaned[key] = d.optional_phone(value)
                elif key == "work_start":
                    cleaned["work_start_min"] = (
                        d.parse_time_of_day(value, key)
                        if isinstance(value, str)
                        else d.require_int(value, key, 0, 1439))
                elif key == "work_end":
                    cleaned["work_end_min"] = (
                        d.parse_time_of_day(value, key)
                        if isinstance(value, str)
                        else d.require_int(value, key, 1, 1440))
                elif key == "work_days":
                    cleaned[key] = d.validate_work_days(value)
                elif key == "commission_bps":
                    cleaned[key] = d.require_int(value, key, 0, 10000)
                elif key in ("license_expires_on",
                             "insurance_expires_on"):
                    cleaned[key] = d.date_str(value, key, required=False)
                elif key == "active":
                    cleaned[key] = d.require_bool(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key, 2000)
            merged = {**row, **cleaned}
            if merged["work_end_min"] <= merged["work_start_min"]:
                raise ValidationError("work_end must be after work_start",
                                      "RANGE")
            self.store.update("photographers", photographer_id, cleaned)
            return self.get_photographer(photographer_id)

    def deactivate_photographer(self, photographer_id):
        return self.update_photographer(photographer_id, active=False)

    def delete_photographer(self, photographer_id):
        with self.store.transaction():
            self.get_photographer(photographer_id)
            self.store.delete("photographers", photographer_id)
        return {"deleted": photographer_id}

    def photographer_warnings(self, warn_days=None):
        if warn_days is None:
            warn_days = self._setting_int("insurance_warn_days")
        d.require_int(warn_days, "warn_days", 0, 3650)
        today = self.today()
        warnings = []
        for person in self.list_photographers():
            for kind, field in (("license", "license_expires_on"),
                                ("insurance", "insurance_expires_on")):
                if not person[field]:
                    continue
                expires = d.parse_date(person[field])
                days = (expires - today).days
                if days < 0:
                    level = "expired"
                elif days <= warn_days:
                    level = "expiring"
                else:
                    continue
                warnings.append({
                    "photographer_id": person["id"],
                    "photographer": person["name"], "kind": kind,
                    "level": level, "expires_on": person[field],
                    "days": days})
        return warnings

    def add_time_off(self, photographer_id, start_date, end_date,
                     reason=""):
        start = d.parse_date(start_date, "start_date")
        end = d.parse_date(end_date, "end_date")
        if end < start:
            raise ValidationError("end_date is before start_date",
                                  "RANGE")
        with self.store.transaction():
            self.get_photographer(photographer_id)
            blocking = ",".join("?" for _ in d.BLOCKING_STATUSES)
            clash = self.store.query(
                "SELECT id FROM bookings WHERE photographer_id = ? "
                f"AND status IN ({blocking}) AND shoot_date BETWEEN ? "
                "AND ?", (photographer_id, *d.BLOCKING_STATUSES,
                          start.isoformat(), end.isoformat()))
            staff_clash = self.store.query(
                "SELECT b.id FROM booking_staff bs JOIN bookings b "
                "ON b.id = bs.booking_id WHERE bs.photographer_id = ? "
                "AND bs.status IN ('assigned', 'confirmed', "
                f"'completed') AND b.status IN ({blocking}) "
                "AND b.shoot_date BETWEEN ? AND ?",
                (photographer_id, *d.BLOCKING_STATUSES,
                 start.isoformat(), end.isoformat()))
            clash_ids = sorted({c["id"] for c in clash + staff_clash})
            if clash_ids:
                raise ConflictError(
                    "photographer has booked shoots in that period: "
                    + ", ".join(str(c) for c in clash_ids),
                    "TIME_OFF_CONFLICT")
            row_id = self.store.insert("time_off", {
                "photographer_id": photographer_id,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "reason": d.optional_text(reason, "reason", 500),
                "created_at": self._stamp()})
            return self.store.require("time_off", row_id, "time_off")

    def list_time_off(self, photographer_id=None):
        if photographer_id is not None:
            self.get_photographer(photographer_id)
            return self.store.all("time_off", "photographer_id = ?",
                                  (photographer_id,),
                                  order="start_date, id")
        return self.store.all("time_off", order="start_date, id")

    def delete_time_off(self, time_off_id):
        with self.store.transaction():
            self.store.require("time_off", time_off_id, "time_off")
            self.store.delete("time_off", time_off_id)
        return {"deleted": time_off_id}

    # -- packages / add-ons ----------------------------------------------
    def add_package(self, name, session_type="portrait", duration_min=60,
                    price_cents=0, currency=None, included_digitals=0,
                    included_prints=0, deposit_percent=None,
                    turnaround_days=14, buffer_min=None, description=""):
        if currency is None:
            currency = self.settings()["currency"]
        if deposit_percent is None:
            deposit_percent = self._setting_int("deposit_percent")
        if buffer_min is None:
            buffer_min = self._setting_int("buffer_min")
        values = {
            "name": d.require_text(name, "name", 200),
            "session_type": d.require_choice(session_type,
                                             "session_type",
                                             d.SESSION_TYPES),
            "duration_min": d.require_int(duration_min, "duration_min",
                                          5, 24 * 60),
            "price_cents": d.require_money(price_cents, "price_cents"),
            "currency": d.validate_currency(currency),
            "included_digitals": d.require_int(included_digitals,
                                               "included_digitals",
                                               0, 100000),
            "included_prints": d.require_int(included_prints,
                                             "included_prints",
                                             0, 100000),
            "deposit_percent": d.require_int(deposit_percent,
                                             "deposit_percent", 0, 100),
            "turnaround_days": d.require_int(turnaround_days,
                                             "turnaround_days", 0, 365),
            "buffer_min": d.require_int(buffer_min, "buffer_min", 0, 480),
            "description": d.optional_text(description, "description"),
            "active": 1, "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("packages", values)
            return self.store.require("packages", row_id, "package")

    def get_package(self, package_id):
        return self.store.require("packages", package_id, "package")

    def list_packages(self, include_inactive=False):
        where = "" if include_inactive else "active = 1"
        return self.store.all("packages", where, order="name, id")

    def update_package(self, package_id, **values):
        allowed = ("name", "session_type", "duration_min", "price_cents",
                   "currency", "included_digitals", "included_prints",
                   "deposit_percent", "turnaround_days", "buffer_min",
                   "description", "active")
        updates = _clean_updates(values, allowed)
        with self.store.transaction():
            self.get_package(package_id)
            cleaned = {}
            for key, value in updates.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, key, 200)
                elif key == "session_type":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.SESSION_TYPES)
                elif key == "duration_min":
                    cleaned[key] = d.require_int(value, key, 5, 24 * 60)
                elif key == "price_cents":
                    cleaned[key] = d.require_money(value, key)
                elif key == "currency":
                    cleaned[key] = d.validate_currency(value)
                elif key in ("included_digitals", "included_prints"):
                    cleaned[key] = d.require_int(value, key, 0, 100000)
                elif key == "deposit_percent":
                    cleaned[key] = d.require_int(value, key, 0, 100)
                elif key == "turnaround_days":
                    cleaned[key] = d.require_int(value, key, 0, 365)
                elif key == "buffer_min":
                    cleaned[key] = d.require_int(value, key, 0, 480)
                elif key == "active":
                    cleaned[key] = d.require_bool(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key)
            self.store.update("packages", package_id, cleaned)
            return self.get_package(package_id)

    def deactivate_package(self, package_id):
        return self.update_package(package_id, active=False)

    def delete_package(self, package_id):
        with self.store.transaction():
            self.get_package(package_id)
            self.store.delete("packages", package_id)
        return {"deleted": package_id}

    def add_package_addon(self, package_id, name, price_cents=0):
        with self.store.transaction():
            self.get_package(package_id)
            row_id = self.store.insert("package_addons", {
                "package_id": package_id,
                "name": d.require_text(name, "name", 200),
                "price_cents": d.require_money(price_cents, "price_cents"),
                "active": 1, "created_at": self._stamp()})
            return self.store.require("package_addons", row_id, "addon")

    def list_package_addons(self, package_id=None):
        if package_id is not None:
            self.get_package(package_id)
            return self.store.all("package_addons", "package_id = ?",
                                  (package_id,), order="name, id")
        return self.store.all("package_addons", order="package_id, name")

    def update_package_addon(self, addon_id, **values):
        updates = _clean_updates(values, ("name", "price_cents",
                                          "active"))
        with self.store.transaction():
            self.store.require("package_addons", addon_id, "addon")
            cleaned = {}
            for key, value in updates.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, key, 200)
                elif key == "price_cents":
                    cleaned[key] = d.require_money(value, key)
                else:
                    cleaned[key] = d.require_bool(value, key)
            self.store.update("package_addons", addon_id, cleaned)
            return self.store.require("package_addons", addon_id, "addon")

    def delete_package_addon(self, addon_id):
        with self.store.transaction():
            self.store.require("package_addons", addon_id, "addon")
            self.store.delete("package_addons", addon_id)
        return {"deleted": addon_id}

    # -- spaces & gear -----------------------------------------------------
    def add_space(self, name, space_type="studio-room", capacity=10,
                  notes=""):
        values = {
            "name": d.require_text(name, "name", 200),
            "space_type": d.require_choice(space_type, "space_type",
                                           d.SPACE_TYPES),
            "capacity": d.require_int(capacity, "capacity", 1, 100000),
            "notes": d.optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp()}
        with self.store.transaction():
            row_id = self.store.insert("spaces", values)
            return self.store.require("spaces", row_id, "space")

    def get_space(self, space_id):
        return self.store.require("spaces", space_id, "space")

    def list_spaces(self, include_inactive=False):
        where = "" if include_inactive else "active = 1"
        return self.store.all("spaces", where, order="name, id")

    def update_space(self, space_id, **values):
        updates = _clean_updates(
            values, ("name", "space_type", "capacity", "notes",
                     "active"))
        with self.store.transaction():
            self.get_space(space_id)
            cleaned = {}
            for key, value in updates.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, key, 200)
                elif key == "space_type":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.SPACE_TYPES)
                elif key == "capacity":
                    cleaned[key] = d.require_int(value, key, 1, 100000)
                elif key == "active":
                    cleaned[key] = d.require_bool(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key)
            self.store.update("spaces", space_id, cleaned)
            return self.get_space(space_id)

    def deactivate_space(self, space_id):
        return self.update_space(space_id, active=False)

    def delete_space(self, space_id):
        with self.store.transaction():
            self.get_space(space_id)
            self.store.delete("spaces", space_id)
        return {"deleted": space_id}

    def add_gear(self, name, category="other", serial="", status="available",
                 maintenance_until="", replacement_cents=0,
                 assigned_photographer_id=None, notes=""):
        values = {
            "name": d.require_text(name, "name", 200),
            "category": d.require_choice(category, "category",
                                         d.GEAR_CATEGORIES),
            "serial": d.optional_text(serial, "serial", 100),
            "status": d.require_choice(status, "status", d.GEAR_STATUSES),
            "maintenance_until": d.date_str(maintenance_until,
                                            "maintenance_until",
                                            required=False),
            "replacement_cents": d.require_money(replacement_cents,
                                                 "replacement_cents"),
            "assigned_photographer_id": assigned_photographer_id,
            "notes": d.optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp()}
        if values["status"] in ("maintenance", "calibration") \
                and not values["maintenance_until"]:
            raise ValidationError(
                "maintenance/calibration gear needs maintenance_until",
                "REQUIRED")
        with self.store.transaction():
            if assigned_photographer_id is not None:
                self.get_photographer(assigned_photographer_id)
            row_id = self.store.insert("gear", values)
            return self.store.require("gear", row_id, "gear")

    def get_gear(self, gear_id):
        return self.store.require("gear", gear_id, "gear")

    def list_gear(self, include_inactive=False, status=None):
        where, params = [], []
        if not include_inactive:
            where.append("active = 1")
        if status:
            d.require_choice(status, "status", d.GEAR_STATUSES)
            where.append("status = ?")
            params.append(status)
        return self.store.all("gear", " AND ".join(where), params,
                              order="category, name, id")

    def update_gear(self, gear_id, **values):
        updates = _clean_updates(
            values, ("name", "category", "serial", "status",
                     "maintenance_until", "replacement_cents",
                     "assigned_photographer_id", "notes", "active"))
        with self.store.transaction():
            row = self.get_gear(gear_id)
            cleaned = {}
            for key, value in updates.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, key, 200)
                elif key == "category":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.GEAR_CATEGORIES)
                elif key == "status":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.GEAR_STATUSES)
                elif key == "maintenance_until":
                    cleaned[key] = d.date_str(value, key, required=False)
                elif key == "replacement_cents":
                    cleaned[key] = d.require_money(value, key)
                elif key == "assigned_photographer_id":
                    if value is not None:
                        self.get_photographer(value)
                    cleaned[key] = value
                elif key == "active":
                    cleaned[key] = d.require_bool(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key, 2000)
            merged = {**row, **cleaned}
            if merged["status"] in ("maintenance", "calibration") \
                    and not merged["maintenance_until"]:
                raise ValidationError(
                    "maintenance/calibration gear needs "
                    "maintenance_until", "REQUIRED")
            self.store.update("gear", gear_id, cleaned)
            return self.get_gear(gear_id)

    def deactivate_gear(self, gear_id):
        return self.update_gear(gear_id, active=False)

    def delete_gear(self, gear_id):
        with self.store.transaction():
            self.get_gear(gear_id)
            self.store.delete("gear", gear_id)
        return {"deleted": gear_id}

    # -- bookings ----------------------------------------------------------
    def _booking_window(self, row):
        """Occupied [start, end) minutes incl. buffer and travel."""
        travel = row["travel_min"] if row["location_type"] != "studio" else 0
        start = row["start_min"] - travel
        end = row["start_min"] + row["duration_min"] + row["buffer_min"] + travel
        return start, end

    def _absolute_window(self, row):
        """Occupied window in absolute minutes (date ordinal based).

        Buffer/travel can push the window across midnight into the
        adjacent day, so same-day minute math is not enough: windows
        are compared on an absolute timeline and candidate queries
        span shoot_date +/- 2 days (duration <= 1440, buffer <= 480,
        travel <= 720, so two days always covers the spill).
        """
        if not row.get("shoot_date"):
            return None
        base = d.parse_date(row["shoot_date"], "shoot_date").toordinal() \
            * 1440
        start, end = self._booking_window(row)
        return base + start, base + end

    def _check_time_off(self, person, row):
        """Time off on any day the occupied window touches."""
        window = self._absolute_window(row)
        if window is None:
            return
        first = date.fromordinal(window[0] // 1440).isoformat()
        last = date.fromordinal(
            max(window[0], window[1] - 1) // 1440).isoformat()
        off = self.store.query(
            "SELECT id FROM time_off WHERE photographer_id = ? AND "
            "start_date <= ? AND end_date >= ?",
            (person["id"], last, first))
        if off:
            raise ConflictError(
                f"{person['name']} is on time off that day",
                "TIME_OFF")

    def _nearby_blocking_bookings(self, shoot_date):
        """Blocking bookings whose windows could overlap that date."""
        shoot = d.parse_date(shoot_date, "shoot_date")
        low = (shoot - timedelta(days=2)).isoformat()
        high = (shoot + timedelta(days=2)).isoformat()
        return self.store.query(
            "SELECT * FROM bookings WHERE shoot_date BETWEEN ? AND ? "
            "AND status IN "
            f"({','.join('?' for _ in d.BLOCKING_STATUSES)})",
            (low, high, *d.BLOCKING_STATUSES))

    def _check_conflicts(self, candidate, exclude_id=None):
        """Photographer/space overlap, hours, time off, gear (in-txn)."""
        if candidate["status"] not in d.BLOCKING_STATUSES:
            return
        if not candidate["shoot_date"]:
            raise ValidationError("a booked shoot needs a shoot_date",
                                  "REQUIRED")
        shoot = d.parse_date(candidate["shoot_date"], "shoot_date")
        if candidate.get("photographer_id"):
            person = self.get_photographer(candidate["photographer_id"])
            if not person["active"]:
                raise ConflictError("photographer is inactive", "INACTIVE")
            if shoot.weekday() not in [int(x) for x in
                                       person["work_days"].split(",")]:
                raise ConflictError(
                    f"{person['name']} does not work on that weekday",
                    "WORKING_HOURS")
            if candidate["start_min"] < person["work_start_min"] or \
                    candidate["start_min"] + candidate["duration_min"] \
                    > person["work_end_min"]:
                raise ConflictError(
                    "shoot is outside the photographer's working hours",
                    "WORKING_HOURS")
            self._check_time_off(person, candidate)
        abs_start, abs_end = self._absolute_window(candidate)
        own_id = exclude_id if exclude_id is not None \
            else candidate.get("id")
        for other in self._nearby_blocking_bookings(
                candidate["shoot_date"]):
            if own_id is not None and other["id"] == own_id:
                continue
            o_start, o_end = self._absolute_window(other)
            if abs_start >= o_end or o_start >= abs_end:
                continue
            if candidate.get("photographer_id") and \
                    other["photographer_id"] == candidate["photographer_id"]:
                raise ConflictError(
                    f"photographer already booked (booking "
                    f"{other['id']}) at that time", "DOUBLE_BOOKED")
            if candidate.get("space_id") and \
                    other["space_id"] == candidate["space_id"]:
                raise ConflictError(
                    f"space already booked (booking {other['id']}) "
                    f"at that time", "DOUBLE_BOOKED")
        # The lead must not already be a second shooter elsewhere,
        # and this booking's own second shooters must be free (and
        # must not be the lead). Inquiry bookings never reach here:
        # they do not block, but inquiry -> booked re-checks all of
        # this because the candidate status is then blocking.
        if candidate.get("photographer_id"):
            self._check_person_staff_assignments(
                candidate, candidate["photographer_id"],
                exclude_booking_id=own_id)
        if own_id is not None:
            for assignment in self.store.all(
                    "booking_staff",
                    "booking_id = ? AND status IN "
                    "('assigned', 'confirmed', 'completed')",
                    (own_id,)):
                self._check_staff_conflict(
                    candidate, assignment["photographer_id"],
                    exclude_assignment=assignment["id"])

    def _check_gear_conflicts(self, booking, gear_id, exclude_link=None):
        gear = self.get_gear(gear_id)
        if not gear["active"]:
            raise ConflictError("gear is inactive", "INACTIVE")
        if gear["status"] in d.GEAR_BLOCKING_STATUSES:
            until = gear["maintenance_until"]
            if not (gear["status"] in ("maintenance", "calibration")
                    and until and booking["shoot_date"]
                    and booking["shoot_date"] > until):
                raise ConflictError(
                    f"gear is {gear['status']}"
                    + (f" until {until}" if until else ""),
                    "GEAR_UNAVAILABLE")
        if booking["status"] not in d.BLOCKING_STATUSES \
                or not booking["shoot_date"]:
            return
        start, end = self._absolute_window(booking)
        shoot = d.parse_date(booking["shoot_date"], "shoot_date")
        low = (shoot - timedelta(days=2)).isoformat()
        high = (shoot + timedelta(days=2)).isoformat()
        rows = self.store.query(
            "SELECT bg.id AS link_id, b.* FROM booking_gear bg JOIN "
            "bookings b ON b.id = bg.booking_id WHERE bg.gear_id = ? "
            "AND bg.status IN ('reserved', 'checked-out') AND "
            "b.shoot_date BETWEEN ? AND ? AND b.status IN "
            f"({','.join('?' for _ in d.BLOCKING_STATUSES)})",
            (gear_id, low, high, *d.BLOCKING_STATUSES))
        for other in rows:
            if other["id"] == booking["id"]:
                continue
            if exclude_link is not None and other["link_id"] == exclude_link:
                continue
            o_start, o_end = self._absolute_window(other)
            if start < o_end and o_start < end:
                raise ConflictError(
                    f"gear already reserved for booking {other['id']} "
                    f"at that time", "GEAR_CONFLICT")

    def add_booking(self, client_id, photographer_id=None, package_id=None,
                    space_id=None, shoot_date="", start="10:00",
                    duration_min=None, buffer_min=None, travel_min=None,
                    location_type="studio", location="", status="inquiry",
                    price_cents=None, currency=None, deposit_cents=None,
                    turnaround_days=None, notes="", series_id="",
                    weather_hold=False, travel_km=0,
                    travel_fee_cents=None):
        if status not in ("inquiry", "booked"):
            raise ValidationError(
                "a booking can only be created as inquiry or booked; "
                "move it through the pipeline afterwards", "PIPELINE")
        start_min = (d.parse_time_of_day(start, "start")
                     if isinstance(start, str)
                     else d.require_int(start, "start", 0, 1439))
        with self.store.transaction():
            client = self.get_client(client_id)
            if not client["active"]:
                raise ConflictError("client is inactive", "INACTIVE")
            package = None
            if package_id is not None:
                package = self.get_package(package_id)
                if not package["active"]:
                    raise ConflictError("package is inactive", "INACTIVE")
            if photographer_id is not None:
                self.get_photographer(photographer_id)
            if space_id is not None:
                space = self.get_space(space_id)
                if not space["active"]:
                    raise ConflictError("space is inactive", "INACTIVE")
            if location_type == "studio" and status == "booked" \
                    and space_id is None:
                pass  # space optional; photographer conflict still checked
            price = price_cents
            if price is None:
                price = package["price_cents"] if package else 0
            price = d.require_money(price, "price_cents")
            cur = currency or (package["currency"] if package
                               else self.settings()["currency"])
            cur = d.validate_currency(cur)
            deposit = deposit_cents
            if deposit is None:
                percent = (package["deposit_percent"] if package
                           else self._setting_int("deposit_percent"))
                deposit = d.percent_of(price, percent)
            deposit = d.require_money(deposit, "deposit_cents")
            if deposit > price:
                raise ValidationError("deposit cannot exceed price",
                                      "RANGE")
            duration = duration_min
            if duration is None:
                duration = package["duration_min"] if package else 60
            duration = d.require_int(duration, "duration_min", 5, 24 * 60)
            if start_min + duration > 24 * 60:
                raise ValidationError("shoot ends after midnight", "RANGE")
            buffer_v = buffer_min
            if buffer_v is None:
                buffer_v = (package["buffer_min"] if package
                            else self._setting_int("buffer_min"))
            buffer_v = d.require_int(buffer_v, "buffer_min", 0, 480)
            travel = travel_min
            if travel is None:
                travel = (0 if location_type == "studio"
                          else self._setting_int("travel_min"))
            travel = d.require_int(travel, "travel_min", 0, 720)
            travel_km = d.require_int(travel_km, "travel_km", 0, 100000)
            if travel_fee_cents is None:
                travel_fee_cents = (0 if location_type == "studio" else
                                    d.travel_fee_cents(
                                        travel_km,
                                        self._setting_int(
                                            "travel_fee_per_km_cents"),
                                        self._setting_int(
                                            "free_travel_km")))
            travel_fee_cents = d.require_money(travel_fee_cents,
                                               "travel_fee_cents")
            turnaround = turnaround_days
            if turnaround is None:
                turnaround = package["turnaround_days"] if package else 14
            values = {
                "client_id": client_id,
                "photographer_id": photographer_id,
                "package_id": package_id, "space_id": space_id,
                "shoot_date": d.date_str(shoot_date, "shoot_date",
                                         required=False),
                "start_min": start_min, "duration_min": duration,
                "buffer_min": buffer_v, "travel_min": travel,
                "travel_km": travel_km,
                "travel_fee_cents": travel_fee_cents,
                "location_type": d.require_choice(
                    location_type, "location_type", d.LOCATION_TYPES),
                "location": d.optional_text(location, "location", 500),
                "status": status, "price_cents": price, "currency": cur,
                "deposit_cents": deposit,
                "turnaround_days": d.require_int(
                    turnaround, "turnaround_days", 0, 365),
                "included_digitals": (package["included_digitals"]
                                      if package else 0),
                "contract_signed": 0, "model_release_signed": 0,
                "minor_consent_signed": 0, "print_release_signed": 0,
                "weather_hold": d.require_bool(weather_hold,
                                               "weather_hold"),
                "series_id": d.optional_text(series_id, "series_id", 100),
                "shot_date": "", "delivered_date": "",
                "stage_due_date": "", "proof_total": 0,
                "proof_selected": 0, "extra_images": 0,
                "extra_image_cents": self._setting_int(
                    "extra_image_cents"),
                "cancel_reason": "",
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(),
            }
            if values["weather_hold"] and location_type != "outdoor":
                raise ValidationError(
                    "weather_hold only applies to outdoor shoots",
                    "WEATHER")
            if status == "booked":
                if not values["shoot_date"]:
                    raise ValidationError(
                        "a booked shoot needs a shoot_date", "REQUIRED")
                if photographer_id is None:
                    raise ValidationError(
                        "a booked shoot needs a photographer", "REQUIRED")
            self._check_conflicts(values)
            row_id = self.store.insert("bookings", values)
            if status == "booked":
                self._create_deposit_schedule(row_id)
            return self.get_booking(row_id)

    def _create_deposit_schedule(self, booking_id):
        """Schedule whatever balance is still owed and not scheduled.

        Runs at creation and on every move into ``booked`` (including
        revive/rebook), so a paid deposit never suppresses recreating
        a voided final row: the unpaid schedule always tops up to
        total - paid-toward-price - due fees (fees carry their own
        due rows). Tips never count as paid toward the price.
        """
        booking = self.get_booking(booking_id)
        today = self.today().isoformat()
        unpaid = self.store.all(
            "payments",
            "booking_id = ? AND status = 'due' AND kind IN "
            "('deposit', 'final', 'installment')", (booking_id,))
        scheduled = sum(p["amount_cents"] for p in unpaid)
        due_fees = self.store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
            "WHERE booking_id = ? AND status = 'due' AND kind = 'fee'",
            (booking_id,)) or 0
        remaining = (self.booking_total_cents(booking_id)
                     - self._paid_toward_cents(booking_id) - due_fees
                     - scheduled)
        if remaining <= 0:
            return []
        created = []
        if not unpaid:
            paid_deposit = self.store.scalar(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
                "WHERE booking_id = ? AND status = 'paid' "
                "AND kind = 'deposit'", (booking_id,)) or 0
            deposit_due = min(
                remaining,
                max(0, booking["deposit_cents"] - paid_deposit))
            if deposit_due > 0:
                created.append(self._insert_payment(
                    booking_id=booking_id,
                    client_id=booking["client_id"], kind="deposit",
                    amount_cents=deposit_due,
                    currency=booking["currency"], status="due",
                    due_date=today))
                remaining -= deposit_due
        if remaining > 0:
            created.append(self._insert_payment(
                booking_id=booking_id, client_id=booking["client_id"],
                kind="final", amount_cents=remaining,
                currency=booking["currency"], status="due",
                due_date=booking["shoot_date"] or today))
        return created

    def get_booking(self, booking_id):
        return self.store.require("bookings", booking_id, "booking")

    def list_bookings(self, status=None, client_id=None,
                      photographer_id=None, date_from="", date_to=""):
        where, params = [], []
        if status:
            d.require_choice(status, "status", d.BOOKING_STATUSES)
            where.append("status = ?")
            params.append(status)
        if client_id is not None:
            where.append("client_id = ?")
            params.append(client_id)
        if photographer_id is not None:
            where.append("photographer_id = ?")
            params.append(photographer_id)
        if date_from:
            where.append("shoot_date >= ?")
            params.append(d.date_str(date_from, "date_from"))
        if date_to:
            where.append("shoot_date <= ?")
            params.append(d.date_str(date_to, "date_to"))
        return self.store.all("bookings", " AND ".join(where), params,
                              order="shoot_date, start_min, id")

    def booking_total_cents(self, booking_id):
        booking = self.get_booking(booking_id)
        addons = self.store.scalar(
            "SELECT COALESCE(SUM(price_cents * quantity), 0) FROM "
            "booking_addons WHERE booking_id = ?", (booking_id,))
        extras = booking["extra_images"] * booking["extra_image_cents"]
        # Due/paid fee payments (gear damage/loss, no-show) are part
        # of what the client owes, so balance and amount due agree.
        fees = self.store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
            "WHERE booking_id = ? AND kind = 'fee' "
            "AND status != 'void'", (booking_id,))
        return (booking["price_cents"] + booking["travel_fee_cents"]
                + (addons or 0) + extras + (fees or 0))

    def booking_balance(self, booking_id):
        booking = self.get_booking(booking_id)
        paid = self._paid_cents(booking_id=booking_id)
        refunded = self._refunded_cents(booking_id=booking_id)
        total = self.booking_total_cents(booking_id)
        return {"booking_id": booking_id, "currency": booking["currency"],
                "total_cents": total, "paid_cents": paid,
                "refunded_cents": refunded,
                "net_paid_cents": paid - refunded,
                "balance_cents": total - (paid - refunded)}

    def _paid_cents(self, booking_id=None, client_id=None,
                    currency=None, exclude_tips=False):
        where = ["status = 'paid'", "kind != 'refund'"]
        params = []
        if exclude_tips:
            where.append("kind != 'tip'")
        if booking_id is not None:
            where.append("booking_id = ?")
            params.append(booking_id)
        if client_id is not None:
            where.append("client_id = ?")
            params.append(client_id)
        if currency is not None:
            where.append("currency = ?")
            params.append(currency)
        return self.store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments WHERE "
            + " AND ".join(where), params) or 0

    def _refunded_cents(self, booking_id=None, client_id=None,
                        currency=None):
        where = ["status = 'paid'", "kind = 'refund'"]
        params = []
        if booking_id is not None:
            where.append("booking_id = ?")
            params.append(booking_id)
        if client_id is not None:
            where.append("client_id = ?")
            params.append(client_id)
        if currency is not None:
            where.append("currency = ?")
            params.append(currency)
        return self.store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments WHERE "
            + " AND ".join(where), params) or 0

    def _paid_toward_cents(self, booking_id):
        """Net money paid toward a booking's total (tips excluded).

        Gift-card redemptions and invoice payments count here: they
        settle what the client owes even though collected-revenue
        views count that money only once, at sale/invoice level.
        """
        return (self._paid_cents(booking_id=booking_id,
                                 exclude_tips=True)
                - self._refunded_cents(booking_id=booking_id))

    def update_booking(self, booking_id, **values):
        allowed = ("photographer_id", "package_id", "space_id",
                   "shoot_date", "start", "duration_min", "buffer_min",
                   "travel_min", "travel_km", "travel_fee_cents",
                   "location_type", "location",
                   "price_cents", "deposit_cents", "turnaround_days",
                   "weather_hold", "notes", "proof_total",
                   "proof_selected", "extra_image_cents")
        updates = _clean_updates(values, allowed)
        with self.store.transaction():
            row = self.get_booking(booking_id)
            if row["status"] in ("archived", "cancelled", "no-show"):
                raise ConflictError(
                    f"{row['status']} bookings are read-only; revive "
                    f"or rebook before editing", "STATE")
            cleaned = {}
            for key, value in updates.items():
                if key == "start":
                    cleaned["start_min"] = (
                        d.parse_time_of_day(value, key)
                        if isinstance(value, str)
                        else d.require_int(value, key, 0, 1439))
                elif key == "shoot_date":
                    cleaned[key] = d.date_str(value, key, required=False)
                elif key in ("photographer_id", "package_id", "space_id"):
                    cleaned[key] = value
                elif key == "duration_min":
                    cleaned[key] = d.require_int(value, key, 5, 24 * 60)
                elif key == "buffer_min":
                    cleaned[key] = d.require_int(value, key, 0, 480)
                elif key == "travel_min":
                    cleaned[key] = d.require_int(value, key, 0, 720)
                elif key == "travel_km":
                    cleaned[key] = d.require_int(value, key, 0, 100000)
                elif key == "location_type":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.LOCATION_TYPES)
                elif key in ("price_cents", "deposit_cents",
                             "extra_image_cents", "travel_fee_cents"):
                    cleaned[key] = d.require_money(value, key)
                elif key == "turnaround_days":
                    cleaned[key] = d.require_int(value, key, 0, 365)
                elif key == "weather_hold":
                    cleaned[key] = d.require_bool(value, key)
                elif key in ("proof_total", "proof_selected"):
                    cleaned[key] = d.require_int(value, key, 0, 1000000)
                else:
                    cleaned[key] = d.optional_text(value, key, 2000)
            merged = {**row, **cleaned}
            if merged["deposit_cents"] > merged["price_cents"]:
                raise ValidationError("deposit cannot exceed price",
                                      "RANGE")
            if merged["start_min"] + merged["duration_min"] > 24 * 60:
                raise ValidationError("shoot ends after midnight", "RANGE")
            if merged["proof_selected"] > merged["proof_total"]:
                raise ValidationError(
                    "proof_selected cannot exceed proof_total", "RANGE")
            if "proof_total" in cleaned or "proof_selected" in cleaned:
                cleaned["extra_images"] = max(
                    0, merged["proof_selected"]
                    - merged["included_digitals"])
                merged["extra_images"] = cleaned["extra_images"]
            if merged["weather_hold"] \
                    and merged["location_type"] != "outdoor":
                raise ValidationError(
                    "weather_hold only applies to outdoor shoots",
                    "WEATHER")
            if merged.get("photographer_id"):
                self.get_photographer(merged["photographer_id"])
            if merged.get("package_id"):
                self.get_package(merged["package_id"])
            if merged.get("space_id"):
                self.get_space(merged["space_id"])
            # Editing onto an inactive photographer/package/space is
            # rejected exactly as at creation (unchanged values are
            # grandfathered so history stays editable).
            for field, table, label in (
                    ("photographer_id", "photographers", "photographer"),
                    ("package_id", "packages", "package"),
                    ("space_id", "spaces", "space")):
                if field in cleaned and cleaned[field] is not None \
                        and cleaned[field] != row[field]:
                    if not self.store.require(table, cleaned[field],
                                              label)["active"]:
                        raise ConflictError(f"{label} is inactive",
                                            "INACTIVE")
            # Location-type / distance edits recompute travel fee and
            # travel minutes: studio means no travel at all, leaving
            # the studio charges the round-trip fee for travel_km.
            if "location_type" in cleaned or "travel_km" in cleaned:
                if merged["location_type"] == "studio":
                    if "travel_fee_cents" not in cleaned:
                        cleaned["travel_fee_cents"] = 0
                    if "travel_min" not in cleaned:
                        cleaned["travel_min"] = 0
                else:
                    if "travel_fee_cents" not in cleaned:
                        cleaned["travel_fee_cents"] = \
                            d.travel_fee_cents(
                                merged["travel_km"],
                                self._setting_int(
                                    "travel_fee_per_km_cents"),
                                self._setting_int("free_travel_km"))
                    if "travel_min" not in cleaned and \
                            row["location_type"] == "studio":
                        cleaned["travel_min"] = self._setting_int(
                            "travel_min")
                merged.update(cleaned)
            # Date/time/people changes re-check every conflict, and
            # reserved gear is re-checked against the new slot.
            self._check_conflicts(merged, exclude_id=booking_id)
            for link in self.store.all(
                    "booking_gear",
                    "booking_id = ? AND status IN "
                    "('reserved', 'checked-out')", (booking_id,)):
                self._check_gear_conflicts(merged, link["gear_id"],
                                           exclude_link=link["id"])
            for assignment in self.store.all(
                    "booking_staff",
                    "booking_id = ? AND status IN "
                    "('assigned', 'confirmed')", (booking_id,)):
                self._check_staff_conflict(
                    merged, assignment["photographer_id"],
                    exclude_assignment=assignment["id"])
            # Price/deposit/travel/extra-image edits reconcile unpaid
            # schedule rows; a price below money already collected
            # is refused.
            money_changed = any(
                key in cleaned for key in
                ("price_cents", "deposit_cents", "travel_fee_cents",
                 "extra_images", "extra_image_cents"))
            if money_changed:
                net_paid = (self._paid_cents(booking_id=booking_id)
                            - self._refunded_cents(booking_id=booking_id))
                if merged["price_cents"] < net_paid:
                    raise ValidationError(
                        "price cannot go below money already collected",
                        "RANGE")
            self.store.update("bookings", booking_id, cleaned)
            if money_changed:
                self._reconcile_schedule(booking_id)
            return self.get_booking(booking_id)

    def _reconcile_schedule(self, booking_id):
        """Rewrite unpaid schedule rows to match the booking total.

        Unpaid deposit/final/installment rows are voided and rebuilt
        from total - paid-toward-price (deposit row is the booking's
        deposit_cents minus deposit money already paid, never a
        re-derived percent of a changed total).
        """
        booking = self.get_booking(booking_id)
        if booking["status"] in ("cancelled", "no-show", "inquiry"):
            return
        for payment in self.store.all(
                "payments",
                "booking_id = ? AND status = 'due' AND kind IN "
                "('deposit', 'final', 'installment')", (booking_id,)):
            self.store.update("payments", payment["id"],
                              {"status": "void"})
        self._create_deposit_schedule(booking_id)

    def delete_booking(self, booking_id):
        with self.store.transaction():
            row = self.get_booking(booking_id)
            if self._paid_cents(booking_id=booking_id):
                raise ConflictError(
                    "booking has collected money; cancel it instead",
                    "STATE")
            for table in ("booking_addons", "booking_gear", "contracts",
                          "booking_staff"):
                for child in self.store.all(table, "booking_id = ?",
                                            (booking_id,)):
                    self.store.delete(table, child["id"])
            for payment in self.store.all("payments", "booking_id = ?",
                                          (booking_id,)):
                self.store.delete("payments", payment["id"])
            for expense in self.store.all("expenses", "booking_id = ?",
                                          (booking_id,)):
                self.store.update("expenses", expense["id"],
                                  {"booking_id": None})
            for entry in self.store.all("waitlist", "booking_id = ?",
                                        (booking_id,)):
                self.store.update("waitlist", entry["id"],
                                  {"booking_id": None})
            self.store.delete("bookings", booking_id)
            return {"deleted": booking_id, "status_was": row["status"]}

    def set_booking_status(self, booking_id, status, on_date=None,
                           reason=""):
        d.require_choice(status, "status", d.BOOKING_STATUSES)
        with self.store.transaction():
            row = self.get_booking(booking_id)
            allowed = d.STATUS_TRANSITIONS.get(row["status"], ())
            if status not in allowed:
                raise ConflictError(
                    f"booking cannot move {row['status']} -> {status}",
                    "PIPELINE")
            if status == "cancelled":
                return self._cancel_booking(row, on_date, reason)
            if status == "no-show":
                return self._no_show_booking(row, on_date)
            updates = {"status": status}
            if status == "inquiry" or (status == "booked"
                                       and row["status"] == "no-show"):
                # Revive/rebook: the old cancellation snapshot no
                # longer governs refunds for the live booking.
                updates.update({
                    "cancelled_on": "", "cancel_forfeit_percent": -1,
                    "cancel_forfeited_cents": -1,
                    "cancel_refund_due_cents": -1, "cancel_reason": ""})
            if status == "booked":
                if not row["shoot_date"]:
                    raise ValidationError(
                        "a booked shoot needs a shoot_date", "REQUIRED")
                if not row["photographer_id"]:
                    raise ValidationError(
                        "a booked shoot needs a photographer", "REQUIRED")
                if row["status"] == "inquiry":
                    if not self.get_client(row["client_id"])["active"]:
                        raise ConflictError("client is inactive",
                                            "INACTIVE")
                    if row["package_id"] and not self.get_package(
                            row["package_id"])["active"]:
                        raise ConflictError("package is inactive",
                                            "INACTIVE")
                    if row["space_id"] and not self.get_space(
                            row["space_id"])["active"]:
                        raise ConflictError("space is inactive",
                                            "INACTIVE")
                candidate = {**row, "status": "booked"}
                # Lead, space, staff (both directions) re-checked.
                self._check_conflicts(candidate, exclude_id=booking_id)
                for link in self.store.all(
                        "booking_gear",
                        "booking_id = ? AND status IN "
                        "('reserved', 'checked-out')", (booking_id,)):
                    self._check_gear_conflicts(candidate, link["gear_id"],
                                               exclude_link=link["id"])
            if status == "shot":
                self._gate_shoot(row)
                shot = d.parse_date(on_date, "on_date", required=False) \
                    or (d.parse_date(row["shoot_date"])
                        if row["shoot_date"] else self.today())
                updates["shot_date"] = shot.isoformat()
                updates["stage_due_date"] = d.stage_due_date(
                    shot, row["turnaround_days"], "culling").isoformat()
            if status in ("culling", "editing", "proofing"):
                base = row["shot_date"] or row["shoot_date"]
                if base:
                    nxt = {"culling": "editing", "editing": "proofing",
                           "proofing": "delivered"}[status]
                    updates["stage_due_date"] = d.stage_due_date(
                        base, row["turnaround_days"], nxt).isoformat()
            if status == "delivered":
                delivered = d.parse_date(on_date, "on_date",
                                         required=False) or self.today()
                updates["delivered_date"] = delivered.isoformat()
                updates["stage_due_date"] = ""
            if status == "archived":
                updates["stage_due_date"] = ""
            self.store.update("bookings", booking_id, updates)
            if status == "booked":
                self._create_deposit_schedule(booking_id)
            return self.get_booking(booking_id)

    def _gate_shoot(self, booking):
        """Contract/minor-consent gate before a shoot can happen."""
        if not booking["contract_signed"]:
            raise ConflictError(
                "contract must be signed before the shoot", "CONTRACT")
        client = self.get_client(booking["client_id"])
        if client["is_minor"] and not (booking["minor_consent_signed"]
                                       and client["guardian_consent"]):
            raise ConflictError(
                "minor consent (guardian) must be signed before the "
                "shoot", "CONSENT")

    def _cancel_booking(self, row, on_date=None, reason=""):
        cancel_date = d.parse_date(on_date, "on_date", required=False) \
            or self.today()
        shoot = d.parse_date(row["shoot_date"], required=False)
        days_notice = (shoot - cancel_date).days if shoot else 9999
        percent = d.forfeit_percent(days_notice) if shoot else 0
        forfeited = d.percent_of(row["deposit_cents"], percent)
        paid = self._paid_cents(booking_id=row["id"])
        refunded = self._refunded_cents(booking_id=row["id"])
        # Refund everything collected except the forfeited deposit;
        # earlier refunds count toward it (no stacking past policy).
        # The snapshot is fixed NOW: later refunds are capped by it
        # regardless of how notice changes as time passes.
        # cancel_refund_due_cents stores the total refund allowance
        # (paid - forfeited); refunds already made count toward it.
        refund_allowance = max(0, paid - forfeited)
        refund_due = max(0, refund_allowance - refunded)
        self.store.update("bookings", row["id"], {
            "status": "cancelled", "stage_due_date": "",
            "cancelled_on": cancel_date.isoformat(),
            "cancel_forfeit_percent": percent,
            "cancel_forfeited_cents": forfeited,
            "cancel_refund_due_cents": refund_allowance,
            "cancel_reason": d.optional_text(reason, "reason", 500)})
        for payment in self.store.all(
                "payments", "booking_id = ? AND status = 'due'",
                (row["id"],)):
            self.store.update("payments", payment["id"],
                              {"status": "void"})
        for link in self.store.all(
                "booking_gear",
                "booking_id = ? AND status IN ('reserved', 'checked-out')",
                (row["id"],)):
            self.store.update("booking_gear", link["id"],
                              {"status": "cancelled"})
        # Completed-but-unpaid assignments are cancelled too: no
        # payroll stays owed for a shoot that will not happen. Paid
        # assignments are history and stay.
        for assignment in self.store.all(
                "booking_staff",
                "booking_id = ? AND status IN "
                "('assigned', 'confirmed', 'completed')", (row["id"],)):
            self.store.update("booking_staff", assignment["id"],
                              {"status": "cancelled"})
        result = self.get_booking(row["id"])
        result["cancellation"] = {
            "days_notice": days_notice if shoot else None,
            "forfeit_percent": percent, "forfeited_cents": forfeited,
            "refund_due_cents": refund_due}
        return result

    def cancel_booking(self, booking_id, on_date=None, reason=""):
        with self.store.transaction():
            row = self.get_booking(booking_id)
            if row["status"] not in ("inquiry", "booked", "no-show"):
                raise ConflictError(
                    f"a {row['status']} booking cannot be cancelled",
                    "PIPELINE")
            return self._cancel_booking(row, on_date, reason)

    def _no_show_booking(self, row, on_date=None):
        fee = d.percent_of(row["price_cents"],
                           self._setting_int("no_show_fee_percent"))
        self.store.update("bookings", row["id"], {
            "status": "no-show", "stage_due_date": ""})
        for payment in self.store.all(
                "payments", "booking_id = ? AND status = 'due'",
                (row["id"],)):
            self.store.update("payments", payment["id"],
                              {"status": "void"})
        for link in self.store.all(
                "booking_gear",
                "booking_id = ? AND status IN ('reserved', 'checked-out')",
                (row["id"],)):
            self.store.update("booking_gear", link["id"],
                              {"status": "cancelled"})
        if fee > 0:
            self._insert_payment(
                booking_id=row["id"], client_id=row["client_id"],
                kind="fee", amount_cents=fee, currency=row["currency"],
                status="due",
                due_date=(d.parse_date(on_date, required=False)
                          or self.today()).isoformat(),
                notes="no-show fee")
        for assignment in self.store.all(
                "booking_staff",
                "booking_id = ? AND status IN "
                "('assigned', 'confirmed', 'completed')", (row["id"],)):
            self.store.update("booking_staff", assignment["id"],
                              {"status": "cancelled"})
        result = self.get_booking(row["id"])
        result["no_show_fee_cents"] = fee
        return result

    def reschedule_booking(self, booking_id, new_date, start=None,
                           reason=""):
        with self.store.transaction():
            row = self.get_booking(booking_id)
            if row["status"] not in ("inquiry", "booked"):
                raise ConflictError(
                    f"a {row['status']} booking cannot be rescheduled",
                    "PIPELINE")
            updates = {"shoot_date": d.date_str(new_date, "new_date")}
            if start is not None:
                updates["start_min"] = (
                    d.parse_time_of_day(start, "start")
                    if isinstance(start, str)
                    else d.require_int(start, "start", 0, 1439))
            if reason:
                updates["notes"] = (row["notes"] + " " if row["notes"]
                                    else "") + f"Rescheduled: {reason}"
            merged = {**row, **updates}
            if merged["start_min"] + merged["duration_min"] > 24 * 60:
                raise ValidationError("shoot ends after midnight", "RANGE")
            self._check_conflicts(merged, exclude_id=booking_id)
            for link in self.store.all(
                    "booking_gear",
                    "booking_id = ? AND status IN "
                    "('reserved', 'checked-out')", (booking_id,)):
                self._check_gear_conflicts(merged, link["gear_id"],
                                           exclude_link=link["id"])
            for assignment in self.store.all(
                    "booking_staff",
                    "booking_id = ? AND status IN "
                    "('assigned', 'confirmed')", (booking_id,)):
                self._check_staff_conflict(
                    merged, assignment["photographer_id"],
                    exclude_assignment=assignment["id"])
            self.store.update("bookings", booking_id, updates)
            # Unpaid final payment follows the new shoot date.
            for payment in self.store.all(
                    "payments",
                    "booking_id = ? AND status = 'due' AND kind = 'final'",
                    (booking_id,)):
                self.store.update("payments", payment["id"],
                                  {"due_date": updates["shoot_date"]})
            return self.get_booking(booking_id)

    def add_recurring_bookings(self, client_id, photographer_id,
                               package_id, first_date, start="10:00",
                               occurrences=4, interval_days=7,
                               space_id=None, location_type="studio",
                               location=""):
        d.require_int(occurrences, "occurrences", 1, 52)
        d.require_int(interval_days, "interval_days", 1, 365)
        first = d.parse_date(first_date, "first_date")
        series_id = "series-" + secrets.token_hex(4)
        created = []
        with self.store.transaction():
            for index in range(occurrences):
                when = first + timedelta(days=index * interval_days)
                created.append(self.add_booking(
                    client_id, photographer_id=photographer_id,
                    package_id=package_id, space_id=space_id,
                    shoot_date=when.isoformat(), start=start,
                    location_type=location_type, location=location,
                    status="booked", series_id=series_id))
        return created

    def set_weather_hold(self, booking_id, hold=True, new_date=None):
        with self.store.transaction():
            row = self.get_booking(booking_id)
            if row["location_type"] != "outdoor":
                raise ValidationError(
                    "weather_hold only applies to outdoor shoots",
                    "WEATHER")
            if row["status"] not in ("inquiry", "booked"):
                raise ConflictError(
                    "weather hold only before the shoot", "STATE")
            self.store.update("bookings", booking_id,
                              {"weather_hold": 1 if hold else 0})
            if new_date:
                return self.reschedule_booking(booking_id, new_date,
                                               reason="weather hold")
            return self.get_booking(booking_id)

    def record_proof_selection(self, booking_id, proof_total=None,
                               proof_selected=None):
        with self.store.transaction():
            row = self.get_booking(booking_id)
            if row["status"] not in ("proofing", "editing", "culling",
                                     "shot", "delivered"):
                raise ConflictError(
                    "proof selection needs a shot booking", "STATE")
            total = row["proof_total"] if proof_total is None else \
                d.require_int(proof_total, "proof_total", 0, 1000000)
            selected = row["proof_selected"] if proof_selected is None \
                else d.require_int(proof_selected, "proof_selected",
                                   0, 1000000)
            if selected > total:
                raise ValidationError(
                    "proof_selected cannot exceed proof_total", "RANGE")
            extra = max(0, selected - row["included_digitals"])
            self.store.update("bookings", booking_id, {
                "proof_total": total, "proof_selected": selected,
                "extra_images": extra})
            self._reconcile_schedule(booking_id)
            result = self.get_booking(booking_id)
            result["extra_images_charge_cents"] = \
                extra * result["extra_image_cents"]
            return result

    # -- booking add-ons & gear -------------------------------------------
    def add_booking_addon(self, booking_id, name, price_cents=0,
                          quantity=1, addon_id=None):
        with self.store.transaction():
            booking = self.get_booking(booking_id)
            if booking["status"] in ("cancelled", "archived", "no-show"):
                raise ConflictError(
                    f"cannot add add-ons to a {booking['status']} "
                    f"booking", "STATE")
            if addon_id is not None:
                addon = self.store.require("package_addons", addon_id,
                                           "addon")
                name = name or addon["name"]
                if not price_cents:
                    price_cents = addon["price_cents"]
            row_id = self.store.insert("booking_addons", {
                "booking_id": booking_id,
                "name": d.require_text(name, "name", 200),
                "price_cents": d.require_money(price_cents, "price_cents"),
                "quantity": d.require_int(quantity, "quantity", 1, 10000),
                "created_at": self._stamp()})
            self._reconcile_schedule(booking_id)
            return self.store.require("booking_addons", row_id, "addon")

    def list_booking_addons(self, booking_id):
        self.get_booking(booking_id)
        return self.store.all("booking_addons", "booking_id = ?",
                              (booking_id,))

    def delete_booking_addon(self, addon_row_id):
        with self.store.transaction():
            addon = self.store.require("booking_addons", addon_row_id,
                                       "addon")
            booking_id = addon["booking_id"]
            addon_total = addon["price_cents"] * addon["quantity"]
            # An add-on the client already paid for is history:
            # removing it would drive the balance negative.
            if self._paid_toward_cents(booking_id) > \
                    self.booking_total_cents(booking_id) - addon_total:
                raise ConflictError(
                    "add-on is already paid for; refund before "
                    "removing it", "STATE")
            self.store.delete("booking_addons", addon_row_id)
            self._reconcile_schedule(booking_id)
        return {"deleted": addon_row_id}

    def reserve_gear(self, booking_id, gear_id):
        with self.store.transaction():
            booking = self.get_booking(booking_id)
            if booking["status"] in ("cancelled", "no-show", "archived"):
                raise ConflictError(
                    f"cannot reserve gear for a {booking['status']} "
                    f"booking", "STATE")
            existing = self.store.query(
                "SELECT id FROM booking_gear WHERE booking_id = ? AND "
                "gear_id = ? AND status IN ('reserved', 'checked-out')",
                (booking_id, gear_id))
            if existing:
                raise ConflictError(
                    "gear already reserved for this booking", "CONFLICT")
            self._check_gear_conflicts(booking, gear_id)
            row_id = self.store.insert("booking_gear", {
                "booking_id": booking_id, "gear_id": gear_id,
                "status": "reserved", "damage_fee_cents": 0,
                "notes": "", "created_at": self._stamp()})
            return self.store.require("booking_gear", row_id,
                                      "booking_gear")

    def list_booking_gear(self, booking_id=None, gear_id=None):
        where, params = [], []
        if booking_id is not None:
            where.append("booking_id = ?")
            params.append(booking_id)
        if gear_id is not None:
            where.append("gear_id = ?")
            params.append(gear_id)
        return self.store.all("booking_gear", " AND ".join(where),
                              params, order="booking_id, id")

    def checkout_gear(self, link_id):
        with self.store.transaction():
            link = self.store.require("booking_gear", link_id,
                                      "booking_gear")
            if link["status"] != "reserved":
                raise ConflictError(
                    f"gear link is {link['status']}, not reserved",
                    "STATE")
            gear = self.get_gear(link["gear_id"])
            booking = self.get_booking(link["booking_id"])
            if not gear["active"]:
                raise ConflictError("gear is inactive", "INACTIVE")
            if gear["status"] in d.GEAR_BLOCKING_STATUSES:
                until = gear["maintenance_until"]
                if not (gear["status"] in ("maintenance",
                                           "calibration")
                        and until and booking["shoot_date"]
                        and booking["shoot_date"] > until):
                    raise ConflictError(
                        f"gear is {gear['status']}"
                        + (f" until {until}" if until else ""),
                        "GEAR_UNAVAILABLE")
            self.store.update("booking_gear", link_id,
                              {"status": "checked-out"})
            return self.store.require("booking_gear", link_id,
                                      "booking_gear")

    def return_gear(self, link_id, condition="returned",
                    damage_fee_cents=None):
        d.require_choice(condition, "condition",
                         ("returned", "damaged", "lost"))
        with self.store.transaction():
            link = self.store.require("booking_gear", link_id,
                                      "booking_gear")
            if link["status"] != "checked-out":
                raise ConflictError(
                    f"gear link is {link['status']}, not checked-out; "
                    f"only checked-out gear can be returned", "STATE")
            gear = self.get_gear(link["gear_id"])
            booking = self.get_booking(link["booking_id"])
            fee = 0
            if condition in ("damaged", "lost"):
                fee = (gear["replacement_cents"]
                       if damage_fee_cents is None
                       else d.require_money(damage_fee_cents,
                                            "damage_fee_cents"))
                self.store.update("gear", gear["id"],
                                  {"status": condition})
            self.store.update("booking_gear", link_id,
                              {"status": condition,
                               "damage_fee_cents": fee})
            if fee > 0:
                self._insert_payment(
                    booking_id=booking["id"],
                    client_id=booking["client_id"], kind="fee",
                    amount_cents=fee, currency=booking["currency"],
                    status="due", due_date=self.today().isoformat(),
                    notes=f"gear {condition}: {gear['name']}")
            result = self.store.require("booking_gear", link_id,
                                        "booking_gear")
            result["damage_fee_cents"] = fee
            return result

    def cancel_gear_reservation(self, link_id):
        with self.store.transaction():
            link = self.store.require("booking_gear", link_id,
                                      "booking_gear")
            if link["status"] not in ("reserved",):
                raise ConflictError(
                    f"gear link is {link['status']}", "STATE")
            self.store.update("booking_gear", link_id,
                              {"status": "cancelled"})
            return self.store.require("booking_gear", link_id,
                                      "booking_gear")

    # -- waitlist ------------------------------------------------------------
    def add_waitlist(self, client_id, package_id=None,
                     photographer_id=None, space_id=None,
                     preferred_date="", start="10:00", notes=""):
        start_min = (d.parse_time_of_day(start, "start")
                     if isinstance(start, str)
                     else d.require_int(start, "start", 0, 1439))
        with self.store.transaction():
            self.get_client(client_id)
            if package_id is not None:
                self.get_package(package_id)
            if photographer_id is not None:
                self.get_photographer(photographer_id)
            if space_id is not None:
                self.get_space(space_id)
            row_id = self.store.insert("waitlist", {
                "client_id": client_id, "package_id": package_id,
                "photographer_id": photographer_id, "space_id": space_id,
                "preferred_date": d.date_str(preferred_date,
                                             "preferred_date",
                                             required=False),
                "start_min": start_min, "status": "waiting",
                "booking_id": None,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self.store.require("waitlist", row_id, "waitlist")

    def list_waitlist(self, status=None):
        where, params = [], []
        if status:
            d.require_choice(status, "status", d.WAITLIST_STATUSES)
            where.append("status = ?")
            params.append(status)
        return self.store.all("waitlist", " AND ".join(where), params,
                              order="preferred_date, id")

    def update_waitlist(self, waitlist_id, **values):
        updates = _clean_updates(values, ("status", "preferred_date",
                                          "notes"))
        with self.store.transaction():
            entry = self.store.require("waitlist", waitlist_id,
                                       "waitlist")
            cleaned = {}
            for key, value in updates.items():
                if key == "status":
                    cleaned[key] = d.require_choice(
                        value, key, d.WAITLIST_STATUSES)
                    if cleaned[key] == "converted":
                        raise ValidationError(
                            "use waitlist-convert to convert", "STATE")
                elif key == "preferred_date":
                    cleaned[key] = d.date_str(value, key, required=False)
                else:
                    cleaned[key] = d.optional_text(value, key)
            if entry["status"] in ("converted", "expired", "cancelled") \
                    and cleaned.get("status", entry["status"]) \
                    != entry["status"]:
                raise ConflictError(
                    f"a {entry['status']} waitlist entry is final",
                    "STATE")
            self.store.update("waitlist", waitlist_id, cleaned)
            return self.store.require("waitlist", waitlist_id, "waitlist")

    def convert_waitlist(self, waitlist_id, shoot_date=None, start=None,
                         photographer_id=None, space_id=None):
        with self.store.transaction():
            entry = self.store.require("waitlist", waitlist_id, "waitlist")
            if entry["status"] not in ("waiting", "offered"):
                raise ConflictError(
                    f"waitlist entry is {entry['status']}", "STATE")
            booking = self.add_booking(
                entry["client_id"],
                photographer_id=photographer_id
                or entry["photographer_id"],
                package_id=entry["package_id"],
                space_id=space_id if space_id is not None
                else entry["space_id"],
                shoot_date=shoot_date or entry["preferred_date"],
                start=start if start is not None else entry["start_min"],
                status="booked")
            self.store.update("waitlist", waitlist_id,
                              {"status": "converted",
                               "booking_id": booking["id"]})
            return booking

    def delete_waitlist(self, waitlist_id):
        with self.store.transaction():
            self.store.require("waitlist", waitlist_id, "waitlist")
            self.store.delete("waitlist", waitlist_id)
        return {"deleted": waitlist_id}

    # -- orders --------------------------------------------------------------
    def add_order(self, client_id, booking_id=None, product_type="print",
                  description="", quantity=1, unit_price_cents=0,
                  lab_cost_cents=0, currency=None, vendor="",
                  status="pending", notes=""):
        if status not in ("pending", "ordered"):
            raise ValidationError(
                "an order can only be created pending or ordered",
                "PIPELINE")
        with self.store.transaction():
            self.get_client(client_id)
            booking = None
            if booking_id is not None:
                booking = self.get_booking(booking_id)
                if booking["status"] == "cancelled":
                    raise ConflictError(
                        "cannot order for a cancelled booking", "STATE")
                if booking["client_id"] != client_id:
                    raise ValidationError(
                        "booking belongs to a different client",
                        "MISMATCH")
            cur = currency or (booking["currency"] if booking
                               else self.settings()["currency"])
            cur = d.validate_currency(cur)
            if booking is not None and cur != booking["currency"]:
                raise ValidationError(
                    "order currency must match the booking currency",
                    "CURRENCY")
            values = {
                "booking_id": booking_id, "client_id": client_id,
                "product_type": d.require_choice(product_type,
                                                 "product_type",
                                                 d.PRODUCT_TYPES),
                "description": d.optional_text(description,
                                               "description", 500),
                "quantity": d.require_int(quantity, "quantity", 1, 100000),
                "unit_price_cents": d.require_money(unit_price_cents,
                                                    "unit_price_cents"),
                "lab_cost_cents": d.require_money(lab_cost_cents,
                                                  "lab_cost_cents"),
                "currency": cur, "status": status,
                "vendor": d.optional_text(vendor, "vendor", 200),
                "tracking": "",
                "ordered_date": (self.today().isoformat()
                                 if status == "ordered" else ""),
                "delivered_date": "",
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()}
            row_id = self.store.insert("orders", values)
            return self._order_view(self.store.require("orders", row_id,
                                                       "order"))

    def _order_view(self, order):
        view = dict(order)
        view["total_cents"] = order["quantity"] * order["unit_price_cents"]
        view["lab_total_cents"] = order["quantity"] * order["lab_cost_cents"]
        view["margin_cents"] = view["total_cents"] - view["lab_total_cents"]
        view["margin_percent"] = (
            d.div_round_half_up(view["margin_cents"] * 100,
                                view["total_cents"])
            if view["total_cents"] else None)
        # Money held for a cancelled order is refund-due until a
        # refund against the order settles it.
        paid = self.store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
            "WHERE order_id = ? AND status = 'paid' "
            "AND kind != 'refund'", (order["id"],)) or 0
        refunded = self.store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
            "WHERE order_id = ? AND status = 'paid' "
            "AND kind = 'refund'", (order["id"],)) or 0
        view["paid_cents"] = paid
        view["refunded_cents"] = refunded
        view["refund_due_cents"] = (
            max(0, paid - refunded)
            if order["status"] == "cancelled" else 0)
        return view

    def get_order(self, order_id):
        return self._order_view(self.store.require("orders", order_id,
                                                   "order"))

    def list_orders(self, status=None, client_id=None, booking_id=None):
        where, params = [], []
        if status:
            d.require_choice(status, "status", d.ORDER_STATUSES)
            where.append("status = ?")
            params.append(status)
        if client_id is not None:
            where.append("client_id = ?")
            params.append(client_id)
        if booking_id is not None:
            where.append("booking_id = ?")
            params.append(booking_id)
        return [self._order_view(o) for o in
                self.store.all("orders", " AND ".join(where), params,
                               order="id DESC")]

    _ORDER_TRANSITIONS = {
        "pending": ("ordered", "cancelled"),
        "ordered": ("in-production", "shipped", "cancelled"),
        "in-production": ("shipped", "cancelled"),
        "shipped": ("delivered",),
        "delivered": (),
        "cancelled": (),
    }

    def set_order_status(self, order_id, status, tracking=None,
                         on_date=None):
        d.require_choice(status, "status", d.ORDER_STATUSES)
        with self.store.transaction():
            order = self.store.require("orders", order_id, "order")
            if status not in self._ORDER_TRANSITIONS[order["status"]]:
                raise ConflictError(
                    f"order cannot move {order['status']} -> {status}",
                    "PIPELINE")
            updates = {"status": status}
            when = (d.parse_date(on_date, required=False)
                    or self.today()).isoformat()
            if status == "ordered":
                updates["ordered_date"] = when
            if status == "delivered":
                updates["delivered_date"] = when
            if tracking is not None:
                updates["tracking"] = d.optional_text(tracking,
                                                      "tracking", 200)
            if status == "cancelled":
                for payment in self.store.all(
                        "payments",
                        "order_id = ? AND status = 'due'", (order_id,)):
                    self.store.update("payments", payment["id"],
                                      {"status": "void"})
            self.store.update("orders", order_id, updates)
            return self.get_order(order_id)

    def update_order(self, order_id, **values):
        updates = _clean_updates(
            values, ("product_type", "description", "quantity",
                     "unit_price_cents", "lab_cost_cents", "vendor",
                     "tracking", "notes"))
        with self.store.transaction():
            order = self.store.require("orders", order_id, "order")
            if order["status"] in ("delivered", "cancelled"):
                raise ConflictError(
                    f"a {order['status']} order is read-only", "STATE")
            cleaned = {}
            for key, value in updates.items():
                if key == "product_type":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.PRODUCT_TYPES)
                elif key == "quantity":
                    cleaned[key] = d.require_int(value, key, 1, 100000)
                elif key in ("unit_price_cents", "lab_cost_cents"):
                    cleaned[key] = d.require_money(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key, 500)
            self.store.update("orders", order_id, cleaned)
            return self.get_order(order_id)

    def delete_order(self, order_id):
        with self.store.transaction():
            self.store.require("orders", order_id, "order")
            if self.store.query(
                    "SELECT id FROM payments WHERE order_id = ? AND "
                    "status = 'paid'", (order_id,)):
                raise ConflictError(
                    "order has collected money; cancel it instead",
                    "STATE")
            for payment in self.store.all("payments", "order_id = ?",
                                          (order_id,)):
                self.store.delete("payments", payment["id"])
            self.store.delete("orders", order_id)
        return {"deleted": order_id}

    # -- payments --------------------------------------------------------------
    def _insert_payment(self, booking_id=None, client_id=None,
                        order_id=None, gift_card_id=None, pack_id=None,
                        invoice_id=None, kind="deposit", amount_cents=0,
                        currency=None, method="card", status="due",
                        due_date="", paid_date="", notes=""):
        values = {
            "booking_id": booking_id, "client_id": client_id,
            "order_id": order_id, "gift_card_id": gift_card_id,
            "pack_id": pack_id, "invoice_id": invoice_id,
            "kind": d.require_choice(kind, "kind", d.PAYMENT_KINDS),
            "amount_cents": d.require_money(amount_cents, "amount_cents",
                                            minimum=1),
            "currency": d.validate_currency(
                currency or self.settings()["currency"]),
            "method": d.require_choice(method, "method",
                                       d.PAYMENT_METHODS),
            "status": d.require_choice(status, "status",
                                       d.PAYMENT_STATUSES),
            "due_date": d.date_str(due_date, "due_date", required=False),
            "paid_date": d.date_str(paid_date, "paid_date",
                                    required=False),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()}
        if values["status"] == "paid" and not values["paid_date"]:
            values["paid_date"] = self.today().isoformat()
        row_id = self.store.insert("payments", values)
        return self.store.require("payments", row_id, "payment")

    def add_payment(self, amount_cents, booking_id=None, client_id=None,
                    order_id=None, kind="installment", currency=None,
                    method="card", status="due", due_date="",
                    paid_date="", notes=""):
        if kind == "refund":
            raise ValidationError(
                "use refund-add for refunds, not a payment labelled "
                "refund", "REFUND")
        if kind in ("gift-card", "pack"):
            raise ValidationError(
                f"{kind} payments are recorded by their ledger, "
                f"not manually", "KIND")
        with self.store.transaction():
            booking = None
            if booking_id is not None:
                booking = self.get_booking(booking_id)
                if booking["status"] == "cancelled" \
                        and status in ("due", "paid"):
                    raise ConflictError(
                        "cannot record payments on a cancelled "
                        "booking", "STATE")
                if client_id is None:
                    client_id = booking["client_id"]
                elif client_id != booking["client_id"]:
                    raise ValidationError(
                        "booking belongs to a different client",
                        "MISMATCH")
            order = None
            if order_id is not None:
                order = self.store.require("orders", order_id, "order")
                if order["status"] == "cancelled" and status == "due":
                    raise ConflictError(
                        "cannot schedule payments on a cancelled order",
                        "STATE")
                if client_id is None:
                    client_id = order["client_id"]
                elif client_id != order["client_id"]:
                    raise ValidationError(
                        "order belongs to a different client",
                        "MISMATCH")
                if booking_id is not None \
                        and order["booking_id"] is not None \
                        and order["booking_id"] != booking_id:
                    raise ValidationError(
                        "order belongs to a different booking",
                        "MISMATCH")
            if client_id is not None:
                self.get_client(client_id)
            cur = currency
            if cur is None and booking is not None:
                cur = booking["currency"]
            if cur is None and order is not None:
                cur = order["currency"]
            if cur is not None:
                cur = d.validate_currency(cur)
                if booking is not None and cur != booking["currency"]:
                    raise ValidationError(
                        "payment currency must match the booking "
                        "currency", "CURRENCY")
                if order is not None and cur != order["currency"]:
                    raise ValidationError(
                        "payment currency must match the order "
                        "currency", "CURRENCY")
            return self._insert_payment(
                booking_id=booking_id, client_id=client_id,
                order_id=order_id, kind=kind, amount_cents=amount_cents,
                currency=cur, method=method, status=status,
                due_date=due_date, paid_date=paid_date, notes=notes)

    def payment_schedule(self, booking_id, deposit_percent=None,
                         installments=1, replace_unpaid=False):
        """Exact-cent schedule: deposit now, balance split, remainder last."""
        d.require_int(installments, "installments", 0, 60)
        with self.store.transaction():
            booking = self.get_booking(booking_id)
            if booking["status"] in ("cancelled", "no-show"):
                raise ConflictError(
                    f"cannot schedule payments on a {booking['status']} "
                    f"booking", "STATE")
            if deposit_percent is not None:
                d.require_int(deposit_percent, "deposit_percent",
                              0, 100)
            unpaid = self.store.all(
                "payments",
                "booking_id = ? AND status = 'due' AND kind IN "
                "('deposit', 'installment', 'final')", (booking_id,))
            # Paid toward the price excludes tips; gift-card
            # redemptions and invoice payments count toward it.
            paid = self._paid_toward_cents(booking_id)
            if unpaid and not replace_unpaid:
                raise ConflictError(
                    "unpaid schedule rows already exist; pass "
                    "replace_unpaid to reschedule", "SCHEDULE")
            if replace_unpaid:
                for payment in unpaid:
                    self.store.update("payments", payment["id"],
                                      {"status": "void"})
            # Schedule reconciles to the full booking total: price +
            # travel + add-ons + extra images + fees. Due fee rows
            # already carry their amount, so they are not scheduled
            # a second time.
            total = self.booking_total_cents(booking_id)
            due_fees = self.store.scalar(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
                "WHERE booking_id = ? AND status = 'due' "
                "AND kind = 'fee'", (booking_id,)) or 0
            remaining = total - paid - due_fees
            if remaining <= 0:
                return []
            if deposit_percent is not None:
                deposit = min(remaining,
                              d.percent_of(total, deposit_percent))
            else:
                # No explicit percent: the booking's deposit_cents
                # as-is (minus deposit money already paid), never a
                # percent re-derived from price and applied to a
                # larger total.
                paid_deposit = self.store.scalar(
                    "SELECT COALESCE(SUM(amount_cents), 0) FROM "
                    "payments WHERE booking_id = ? AND status = 'paid' "
                    "AND kind = 'deposit'", (booking_id,)) or 0
                deposit = min(
                    remaining,
                    max(0, booking["deposit_cents"] - paid_deposit))
            created = []
            today = self.today()
            shoot = d.parse_date(booking["shoot_date"], required=False)
            if deposit > 0:
                created.append(self._insert_payment(
                    booking_id=booking_id, client_id=booking["client_id"],
                    kind="deposit", amount_cents=deposit,
                    currency=booking["currency"], status="due",
                    due_date=today.isoformat()))
            balance = remaining - deposit
            if balance > 0:
                count = max(installments, 1)
                share = balance // count
                for index in range(count):
                    amount = share if index < count - 1 else \
                        balance - share * (count - 1)
                    if amount <= 0:
                        continue
                    if shoot and shoot > today:
                        span = (shoot - today).days
                        due = today + timedelta(
                            days=max(0, span * (index + 1) // count))
                    else:
                        due = today + timedelta(days=30 * index)
                    kind = "final" if index == count - 1 else "installment"
                    created.append(self._insert_payment(
                        booking_id=booking_id,
                        client_id=booking["client_id"], kind=kind,
                        amount_cents=amount,
                        currency=booking["currency"], status="due",
                        due_date=due.isoformat()))
            return created

    def record_payment(self, payment_id, paid_date=None, method=None):
        with self.store.transaction():
            payment = self.store.require("payments", payment_id,
                                         "payment")
            if payment["status"] == "paid":
                raise ConflictError("payment is already paid", "STATE")
            if payment["status"] == "void":
                raise ConflictError("payment is void", "STATE")
            if payment["booking_id"] is not None:
                booking = self.get_booking(payment["booking_id"])
                if booking["status"] == "cancelled":
                    raise ConflictError(
                        "cannot record payments on a cancelled "
                        "booking", "STATE")
            updates = {"status": "paid",
                       "paid_date": (d.parse_date(paid_date,
                                                  required=False)
                                     or self.today()).isoformat()}
            if method:
                updates["method"] = d.require_choice(
                    method, "method", d.PAYMENT_METHODS)
            self.store.update("payments", payment_id, updates)
            return self.store.require("payments", payment_id, "payment")

    def list_payments(self, booking_id=None, client_id=None, status=None):
        where, params = [], []
        if booking_id is not None:
            where.append("booking_id = ?")
            params.append(booking_id)
        if client_id is not None:
            where.append("client_id = ?")
            params.append(client_id)
        if status:
            d.require_choice(status, "status", d.PAYMENT_STATUSES)
            where.append("status = ?")
            params.append(status)
        return self.store.all("payments", " AND ".join(where), params,
                              order="due_date, id")

    def update_payment(self, payment_id, **values):
        updates = _clean_updates(
            values, ("amount_cents", "due_date", "method", "kind",
                     "notes"))
        with self.store.transaction():
            payment = self.store.require("payments", payment_id,
                                         "payment")
            if payment["status"] == "paid":
                raise ConflictError(
                    "paid payments are history and cannot be edited",
                    "STATE")
            cleaned = {}
            for key, value in updates.items():
                if key == "amount_cents":
                    cleaned[key] = d.require_money(value, key, minimum=1)
                elif key == "due_date":
                    cleaned[key] = d.date_str(value, key, required=False)
                elif key == "method":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.PAYMENT_METHODS)
                elif key == "kind":
                    if value == "refund":
                        raise ValidationError(
                            "use refund-add for refunds", "REFUND")
                    if value in ("gift-card", "pack"):
                        raise ValidationError(
                            f"{value} payments are recorded by "
                            f"their ledger, not manually", "KIND")
                    cleaned[key] = d.require_choice(value, key,
                                                    d.PAYMENT_KINDS)
                else:
                    cleaned[key] = d.optional_text(value, key)
            self.store.update("payments", payment_id, cleaned)
            return self.store.require("payments", payment_id, "payment")

    def void_payment(self, payment_id):
        with self.store.transaction():
            payment = self.store.require("payments", payment_id,
                                         "payment")
            if payment["status"] == "paid":
                raise ConflictError(
                    "paid payments are history and cannot be voided; "
                    "record a refund instead", "STATE")
            self.store.update("payments", payment_id, {"status": "void"})
            return self.store.require("payments", payment_id, "payment")

    def delete_payment(self, payment_id):
        with self.store.transaction():
            payment = self.store.require("payments", payment_id,
                                         "payment")
            if payment["status"] == "paid":
                raise ConflictError(
                    "paid payments are history and cannot be deleted",
                    "STATE")
            self.store.delete("payments", payment_id)
        return {"deleted": payment_id}

    def add_refund(self, amount_cents, booking_id=None, client_id=None,
                   method="bank-transfer", paid_date=None, reason="",
                   override=False, currency=None, order_id=None):
        amount = d.require_money(amount_cents, "amount_cents", minimum=1)
        with self.store.transaction():
            booking = None
            if booking_id is not None:
                booking = self.get_booking(booking_id)
                if client_id is None:
                    client_id = booking["client_id"]
                elif client_id != booking["client_id"]:
                    raise ValidationError(
                        "booking belongs to a different client",
                        "MISMATCH")
            order = None
            if order_id is not None:
                order = self.store.require("orders", order_id, "order")
                if client_id is None:
                    client_id = order["client_id"]
                elif client_id != order["client_id"]:
                    raise ValidationError(
                        "order belongs to a different client",
                        "MISMATCH")
                if booking_id is not None \
                        and order["booking_id"] is not None \
                        and order["booking_id"] != booking_id:
                    raise ValidationError(
                        "order belongs to a different booking",
                        "MISMATCH")
            if client_id is not None:
                self.get_client(client_id)
            if booking_id is None and client_id is None \
                    and order_id is None:
                raise ValidationError(
                    "a refund needs a booking or a client", "REQUIRED")
            # One currency per refund; caps are computed in that
            # currency only, never summed across currencies.
            if booking is not None:
                cur = booking["currency"]
            elif order is not None:
                cur = order["currency"]
            elif currency is not None:
                cur = d.validate_currency(currency)
            else:
                held_currencies = [row["currency"] for row in
                                   self.store.query(
                                       "SELECT DISTINCT currency FROM "
                                       "payments WHERE client_id = ? "
                                       "AND status = 'paid' "
                                       "AND kind != 'refund'",
                                       (client_id,))]
                if len(held_currencies) > 1:
                    raise ValidationError(
                        "client has payments in several currencies; "
                        "pass currency for the refund", "CURRENCY")
                cur = held_currencies[0] if held_currencies \
                    else self.settings()["currency"]
            if currency is not None \
                    and d.validate_currency(currency) != cur:
                raise ValidationError(
                    "refund currency must match the booking/order "
                    "currency", "CURRENCY")
            if order_id is not None:
                paid = self.store.scalar(
                    "SELECT COALESCE(SUM(amount_cents), 0) FROM "
                    "payments WHERE order_id = ? AND status = 'paid' "
                    "AND kind != 'refund' AND currency = ?",
                    (order_id, cur)) or 0
                refunded = self.store.scalar(
                    "SELECT COALESCE(SUM(amount_cents), 0) FROM "
                    "payments WHERE order_id = ? AND status = 'paid' "
                    "AND kind = 'refund' AND currency = ?",
                    (order_id, cur)) or 0
            elif booking_id is not None:
                paid = self._paid_cents(booking_id=booking_id,
                                        currency=cur)
                refunded = self._refunded_cents(booking_id=booking_id,
                                                currency=cur)
            else:
                paid = self._paid_cents(client_id=client_id,
                                        currency=cur)
                refunded = self._refunded_cents(client_id=client_id,
                                                currency=cur)
            if amount > paid - refunded:
                raise ValidationError(
                    "refund exceeds money actually held "
                    f"({paid - refunded} cents)", "REFUND_CAP")
            if booking is not None and booking["status"] == "cancelled" \
                    and not override:
                # Policy cap fixed at cancellation time (snapshot),
                # in both directions: waiting past the shoot does
                # not unlock the forfeited deposit, and an early
                # cancellation keeps its full refund allowance.
                booking_paid = self._paid_cents(
                    booking_id=booking_id, currency=cur)
                booking_refunded = self._refunded_cents(
                    booking_id=booking_id, currency=cur)
                snapshot = booking.get("cancel_refund_due_cents", -1)
                if snapshot is not None and snapshot >= 0:
                    allowed = snapshot
                else:
                    # Legacy row cancelled before snapshots existed:
                    # recompute the tier with notice clamped at 0
                    # days, so the cap never disables itself once
                    # the shoot date has passed (worst case the full
                    # deposit is forfeited).
                    shoot = d.parse_date(booking["shoot_date"],
                                         required=False)
                    percent = d.forfeit_percent(
                        max(0, (shoot - self.today()).days)) \
                        if shoot else 0
                    allowed = max(0, booking_paid - d.percent_of(
                        booking["deposit_cents"], percent))
                if booking_refunded + amount > allowed:
                    raise ValidationError(
                        "refund would exceed the cancellation policy "
                        "amount; pass override for an exception",
                        "REFUND_CAP")
            return self._insert_payment(
                booking_id=booking_id, client_id=client_id,
                order_id=order_id, kind="refund",
                amount_cents=amount, currency=cur,
                method=method, status="paid",
                paid_date=(d.parse_date(paid_date, required=False)
                           or self.today()).isoformat(),
                notes=reason)

    def add_tip(self, booking_id, amount_cents, method="card",
                paid_date=None):
        with self.store.transaction():
            booking = self.get_booking(booking_id)
            if booking["status"] in ("cancelled", "archived"):
                raise ConflictError(
                    f"cannot tip on a {booking['status']} booking",
                    "STATE")
            return self._insert_payment(
                booking_id=booking_id, client_id=booking["client_id"],
                kind="tip",
                amount_cents=d.require_money(amount_cents, "amount_cents",
                                             minimum=1),
                currency=booking["currency"], method=method,
                status="paid",
                paid_date=(d.parse_date(paid_date, required=False)
                           or self.today()).isoformat())

    # -- gift cards --------------------------------------------------------------
    def add_gift_card(self, amount_cents, code=None, currency=None,
                      expires_date="", purchaser="", recipient="",
                      client_id=None, method="card", record_payment=True):
        amount = d.require_money(amount_cents, "amount_cents", minimum=1)
        code = (d.require_text(code, "code", 64) if code
                else "GC-" + secrets.token_hex(4).upper())
        with self.store.transaction():
            if client_id is not None:
                self.get_client(client_id)
            cur = d.validate_currency(currency
                                      or self.settings()["currency"])
            row_id = self.store.insert("gift_cards", {
                "code": code, "initial_cents": amount,
                "balance_cents": amount, "currency": cur,
                "status": "active",
                "expires_date": d.date_str(expires_date, "expires_date",
                                           required=False),
                "purchaser": d.optional_text(purchaser, "purchaser", 200),
                "recipient": d.optional_text(recipient, "recipient", 200),
                "notes": "", "created_at": self._stamp()})
            self.store.insert("gift_card_ledger", {
                "gift_card_id": row_id, "booking_id": None,
                "delta_cents": amount, "reason": "issued",
                "idempotency_key": f"issue:{row_id}",
                "created_at": self._stamp()})
            if record_payment:
                self._insert_payment(
                    client_id=client_id, gift_card_id=row_id,
                    kind="gift-card", amount_cents=amount, currency=cur,
                    method=method, status="paid",
                    paid_date=self.today().isoformat(),
                    notes=f"gift card {code} issued")
            return self.store.require("gift_cards", row_id, "gift_card")

    def get_gift_card(self, gift_card_id=None, code=None):
        if code:
            rows = self.store.all("gift_cards", "code = ?", (code,))
            if not rows:
                raise NotFoundError(f"gift card {code} not found")
            return rows[0]
        return self.store.require("gift_cards", gift_card_id,
                                  "gift_card")

    def list_gift_cards(self, status=None):
        where, params = [], []
        if status:
            d.require_choice(status, "status", d.GIFT_CARD_STATUSES)
            where.append("status = ?")
            params.append(status)
        return self.store.all("gift_cards", " AND ".join(where), params,
                              order="id DESC")

    def redeem_gift_card(self, code, amount_cents, booking_id=None,
                         idempotency_key=None):
        amount = d.require_money(amount_cents, "amount_cents", minimum=1)
        with self.store.transaction():
            card = self.get_gift_card(code=code)
            key = idempotency_key or f"redeem:{card['id']}:{secrets.token_hex(6)}"
            existing = self.store.all("gift_card_ledger",
                                      "idempotency_key = ?", (key,))
            if existing:
                row = existing[0]
                if row["gift_card_id"] != card["id"] \
                        or row["reason"] != "redeemed" \
                        or row["delta_cents"] != -amount \
                        or row["booking_id"] != booking_id:
                    raise ConflictError(
                        "idempotency key was already used for a "
                        "different gift-card operation", "IDEMPOTENCY")
                return {"gift_card": card, "ledger": row,
                        "duplicate": True}
            if card["status"] != "active":
                raise ConflictError(
                    f"gift card is {card['status']}", "STATE")
            if card["expires_date"] \
                    and card["expires_date"] < self.today().isoformat():
                self.store.update("gift_cards", card["id"],
                                  {"status": "expired"})
                raise ConflictError("gift card has expired", "EXPIRED")
            if amount > card["balance_cents"]:
                raise ValidationError(
                    "redemption exceeds gift card balance", "RANGE")
            booking = None
            if booking_id is not None:
                booking = self.get_booking(booking_id)
                if booking["currency"] != card["currency"]:
                    raise ValidationError(
                        "gift card currency must match the booking",
                        "CURRENCY")
                if booking["status"] in ("cancelled", "no-show",
                                         "archived"):
                    raise ConflictError(
                        f"cannot redeem against a "
                        f"{booking['status']} booking", "STATE")
                due = self.booking_total_cents(booking_id) \
                    - self._paid_toward_cents(booking_id)
                if amount > max(0, due):
                    raise ValidationError(
                        "redemption exceeds the booking balance due "
                        f"({max(0, due)} cents)", "RANGE")
            balance = card["balance_cents"] - amount
            self.store.update("gift_cards", card["id"], {
                "balance_cents": balance,
                "status": "redeemed" if balance == 0 else "active"})
            ledger_id = self.store.insert("gift_card_ledger", {
                "gift_card_id": card["id"], "booking_id": booking_id,
                "delta_cents": -amount, "reason": "redeemed",
                "idempotency_key": key, "created_at": self._stamp()})
            if booking is not None:
                self._insert_payment(
                    booking_id=booking_id,
                    client_id=booking["client_id"],
                    gift_card_id=card["id"], kind="gift-card",
                    amount_cents=amount, currency=card["currency"],
                    method="gift-card", status="paid",
                    paid_date=self.today().isoformat(),
                    notes=f"gift card {code} redeemed")
            return {"gift_card": self.get_gift_card(card["id"]),
                    "ledger": self.store.require("gift_card_ledger",
                                                 ledger_id, "ledger"),
                    "duplicate": False}

    def void_gift_card(self, gift_card_id):
        with self.store.transaction():
            card = self.get_gift_card(gift_card_id)
            if card["status"] == "redeemed":
                raise ConflictError(
                    "a fully redeemed gift card cannot be voided",
                    "STATE")
            if card["status"] == "void":
                return card
            balance = card["balance_cents"]
            if balance > 0:
                # Settle the liability visibly instead of stranding
                # it: ledger entry zeroes the balance and a refund
                # payment records the money returned.
                self.store.insert("gift_card_ledger", {
                    "gift_card_id": gift_card_id, "booking_id": None,
                    "delta_cents": -balance, "reason": "void",
                    "idempotency_key": f"void:{gift_card_id}",
                    "created_at": self._stamp()})
                sale = self.store.query(
                    "SELECT client_id FROM payments WHERE "
                    "gift_card_id = ? AND kind = 'gift-card' "
                    "AND booking_id IS NULL AND status = 'paid' "
                    "ORDER BY id LIMIT 1", (gift_card_id,))
                self._insert_payment(
                    client_id=sale[0]["client_id"] if sale else None,
                    gift_card_id=gift_card_id, kind="refund",
                    amount_cents=balance, currency=card["currency"],
                    method="bank-transfer", status="paid",
                    paid_date=self.today().isoformat(),
                    notes=f"gift card {card['code']} voided; "
                          f"balance refunded")
            self.store.update("gift_cards", gift_card_id,
                              {"status": "void", "balance_cents": 0})
            return self.get_gift_card(gift_card_id)

    def gift_card_ledger(self, gift_card_id):
        self.get_gift_card(gift_card_id)
        return self.store.all("gift_card_ledger", "gift_card_id = ?",
                              (gift_card_id,))

    # -- session packs / memberships --------------------------------------------
    def add_pack(self, client_id, total_credits, name="Session pack",
                 price_cents=0, currency=None, expires_date="",
                 method="card", record_payment=True):
        credits = d.require_int(total_credits, "total_credits", 1, 10000)
        price = d.require_money(price_cents, "price_cents")
        with self.store.transaction():
            self.get_client(client_id)
            cur = d.validate_currency(currency
                                      or self.settings()["currency"])
            row_id = self.store.insert("packs", {
                "client_id": client_id,
                "name": d.require_text(name, "name", 200),
                "total_credits": credits, "used_credits": 0,
                "price_cents": price, "currency": cur,
                "expires_date": d.date_str(expires_date, "expires_date",
                                           required=False),
                "status": "active", "notes": "",
                "created_at": self._stamp()})
            self.store.insert("pack_ledger", {
                "pack_id": row_id, "booking_id": None, "delta": credits,
                "reason": "issued",
                "idempotency_key": f"pack-issue:{row_id}",
                "created_at": self._stamp()})
            if record_payment and price > 0:
                self._insert_payment(
                    client_id=client_id, pack_id=row_id, kind="pack",
                    amount_cents=price, currency=cur, method=method,
                    status="paid", paid_date=self.today().isoformat(),
                    notes=f"session pack {name}")
            return self.store.require("packs", row_id, "pack")

    def get_pack(self, pack_id):
        return self.store.require("packs", pack_id, "pack")

    def list_packs(self, client_id=None, status=None):
        where, params = [], []
        if client_id is not None:
            where.append("client_id = ?")
            params.append(client_id)
        if status:
            d.require_choice(status, "status", d.PACK_STATUSES)
            where.append("status = ?")
            params.append(status)
        return self.store.all("packs", " AND ".join(where), params,
                              order="id DESC")

    def use_pack_credit(self, pack_id, booking_id=None, credits=1,
                        idempotency_key=None):
        credits = d.require_int(credits, "credits", 1, 1000)
        with self.store.transaction():
            pack = self.get_pack(pack_id)
            key = idempotency_key or \
                f"pack-use:{pack_id}:{secrets.token_hex(6)}"
            existing = self.store.all("pack_ledger",
                                      "idempotency_key = ?", (key,))
            if existing:
                row = existing[0]
                if row["pack_id"] != pack_id \
                        or row["reason"] != "used" \
                        or row["delta"] != -credits \
                        or row["booking_id"] != booking_id:
                    raise ConflictError(
                        "idempotency key was already used for a "
                        "different pack operation", "IDEMPOTENCY")
                return {"pack": pack, "ledger": row,
                        "duplicate": True}
            if pack["status"] != "active":
                raise ConflictError(f"pack is {pack['status']}", "STATE")
            if pack["expires_date"] \
                    and pack["expires_date"] < self.today().isoformat():
                self.store.update("packs", pack_id, {"status": "expired"})
                raise ConflictError("pack has expired", "EXPIRED")
            remaining = pack["total_credits"] - pack["used_credits"]
            if credits > remaining:
                raise ValidationError(
                    f"pack has {remaining} credit(s) left", "RANGE")
            if booking_id is not None:
                booking = self.get_booking(booking_id)
                if booking["client_id"] != pack["client_id"]:
                    raise ValidationError(
                        "pack belongs to a different client", "MISMATCH")
                if booking["status"] not in (
                        "inquiry", "booked", "shot", "culling",
                        "editing", "proofing"):
                    raise ConflictError(
                        f"cannot use credits on a "
                        f"{booking['status']} booking", "STATE")
            used = pack["used_credits"] + credits
            self.store.update("packs", pack_id, {
                "used_credits": used,
                "status": "exhausted" if used >= pack["total_credits"]
                else "active"})
            ledger_id = self.store.insert("pack_ledger", {
                "pack_id": pack_id, "booking_id": booking_id,
                "delta": -credits, "reason": "used",
                "idempotency_key": key, "created_at": self._stamp()})
            return {"pack": self.get_pack(pack_id),
                    "ledger": self.store.require("pack_ledger", ledger_id,
                                                 "ledger"),
                    "duplicate": False}

    def refund_pack_credit(self, pack_id, credits=1, booking_id=None,
                           idempotency_key=None):
        credits = d.require_int(credits, "credits", 1, 1000)
        with self.store.transaction():
            pack = self.get_pack(pack_id)
            key = idempotency_key or \
                f"pack-refund:{pack_id}:{secrets.token_hex(6)}"
            existing = self.store.all("pack_ledger",
                                      "idempotency_key = ?", (key,))
            if existing:
                row = existing[0]
                if row["pack_id"] != pack_id \
                        or row["reason"] != "refunded" \
                        or row["delta"] != credits \
                        or row["booking_id"] != booking_id:
                    raise ConflictError(
                        "idempotency key was already used for a "
                        "different pack operation", "IDEMPOTENCY")
                return {"pack": pack, "ledger": row,
                        "duplicate": True}
            if pack["status"] not in ("active", "exhausted"):
                raise ConflictError(
                    f"cannot refund credits on a {pack['status']} "
                    f"pack", "STATE")
            if booking_id is not None:
                booking = self.get_booking(booking_id)
                if booking["client_id"] != pack["client_id"]:
                    raise ValidationError(
                        "pack belongs to a different client",
                        "MISMATCH")
            if credits > pack["used_credits"]:
                raise ValidationError(
                    "cannot refund more credits than were used", "RANGE")
            used = pack["used_credits"] - credits
            status = pack["status"]
            if status == "exhausted":
                status = "active"
            self.store.update("packs", pack_id,
                              {"used_credits": used, "status": status})
            ledger_id = self.store.insert("pack_ledger", {
                "pack_id": pack_id, "booking_id": booking_id,
                "delta": credits, "reason": "refunded",
                "idempotency_key": key, "created_at": self._stamp()})
            return {"pack": self.get_pack(pack_id),
                    "ledger": self.store.require("pack_ledger", ledger_id,
                                                 "ledger"),
                    "duplicate": False}

    def void_pack(self, pack_id):
        with self.store.transaction():
            self.get_pack(pack_id)
            self.store.update("packs", pack_id, {"status": "void"})
            return self.get_pack(pack_id)

    def pack_ledger(self, pack_id):
        self.get_pack(pack_id)
        return self.store.all("pack_ledger", "pack_id = ?", (pack_id,))

    # -- invoices ------------------------------------------------------------------
    def create_invoice(self, client_id, lines, booking_id=None,
                       currency=None, issued_date=None, due_date=None,
                       vat_bps=None, notes=""):
        """Lines: [{description, quantity, unit_cents, vat_bps?}]."""
        if not lines:
            raise ValidationError("an invoice needs at least one line",
                                  "REQUIRED")
        with self.store.transaction():
            self.get_client(client_id)
            booking = None
            if booking_id is not None:
                booking = self.get_booking(booking_id)
                if booking["client_id"] != client_id:
                    raise ValidationError(
                        "booking belongs to a different client",
                        "MISMATCH")
            cur = d.validate_currency(
                currency or (booking["currency"] if booking
                             else self.settings()["currency"]))
            if booking is not None and cur != booking["currency"]:
                raise ValidationError(
                    "invoice currency must match the booking currency",
                    "CURRENCY")
            default_vat = self._setting_int("vat_bps") \
                if vat_bps is None else d.require_int(vat_bps, "vat_bps",
                                                      0, 10000)
            issued = d.parse_date(issued_date, required=False) \
                or self.today()
            due = d.parse_date(due_date, required=False) or (
                issued + timedelta(
                    days=self._setting_int("invoice_due_days")))
            if due < issued:
                raise ValidationError(
                    "invoice due_date is before issued_date", "RANGE")
            prepared = []
            subtotal = vat_total = 0
            for line in lines:
                if not isinstance(line, dict):
                    raise ValidationError("invoice lines must be objects",
                                          "TYPE")
                qty = d.require_int(line.get("quantity", 1), "quantity",
                                    1, 100000)
                unit = d.require_money(line.get("unit_cents", 0),
                                       "unit_cents")
                line_vat_bps = d.require_int(
                    line.get("vat_bps", default_vat), "vat_bps", 0, 10000)
                line_total = qty * unit
                _, line_vat = d.vat_split(line_total, line_vat_bps)
                prepared.append({
                    "description": d.require_text(
                        line.get("description", ""), "description", 500),
                    "quantity": qty, "unit_cents": unit,
                    "vat_bps": line_vat_bps,
                    "line_total_cents": line_total,
                    "line_vat_cents": line_vat})
                subtotal += line_total - line_vat
                vat_total += line_vat
            total = subtotal + vat_total
            if total <= 0:
                raise ValidationError("invoice total must be > 0",
                                      "RANGE")
            highest = 0
            for existing in self.store.all("invoices"):
                suffix = existing["number"].rsplit("-", 1)[-1]
                if suffix.isdigit():
                    highest = max(highest, int(suffix))
            # Persistent counter: numbers are never reused, even if
            # invoices are deleted or an older backup is restored
            # (the counter never goes below existing numbers).
            try:
                counter = int(self.settings().get(
                    INVOICE_COUNTER_KEY, "0"))
            except (TypeError, ValueError):
                counter = 0
            next_number = max(counter, highest) + 1
            self.store.set_setting(INVOICE_COUNTER_KEY,
                                   str(next_number))
            number = f"INV-{next_number:04d}"
            invoice_id = self.store.insert("invoices", {
                "number": number, "client_id": client_id,
                "booking_id": booking_id, "currency": cur,
                "issued_date": issued.isoformat(),
                "due_date": due.isoformat(), "status": "open",
                "vat_bps": default_vat, "subtotal_cents": subtotal,
                "vat_cents": vat_total, "total_cents": total,
                "payment_id": None,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for line in prepared:
                self.store.insert("invoice_lines",
                                  {**line, "invoice_id": invoice_id,
                                   "created_at": self._stamp()})
            return self.get_invoice(invoice_id)

    def get_invoice(self, invoice_id):
        invoice = self.store.require("invoices", invoice_id, "invoice")
        invoice["lines"] = self.store.all("invoice_lines",
                                          "invoice_id = ?", (invoice_id,))
        return invoice

    def list_invoices(self, status=None, client_id=None):
        where, params = [], []
        if status:
            d.require_choice(status, "status", d.INVOICE_STATUSES)
            where.append("status = ?")
            params.append(status)
        if client_id is not None:
            where.append("client_id = ?")
            params.append(client_id)
        return self.store.all("invoices", " AND ".join(where), params,
                              order="id DESC")

    def set_invoice_status(self, invoice_id, status,
                           record_payment=True, method="card"):
        d.require_choice(status, "status", d.INVOICE_STATUSES)
        with self.store.transaction():
            invoice = self.store.require("invoices", invoice_id,
                                         "invoice")
            if invoice["status"] == "paid" and status == "open":
                raise ConflictError(
                    "a paid invoice cannot reopen; void it instead",
                    "STATE")
            if invoice["status"] == "void" and status != "void":
                raise ConflictError("a void invoice is final", "STATE")
            updates = {"status": status}
            if status == "paid" and invoice["status"] != "paid" \
                    and record_payment:
                if invoice["booking_id"] is not None:
                    due = self.booking_total_cents(
                        invoice["booking_id"]) \
                        - self._paid_toward_cents(invoice["booking_id"])
                    if due <= 0:
                        raise ConflictError(
                            "booking is already fully paid; mark the "
                            "invoice paid without recording a payment "
                            "to avoid counting the money twice",
                            "STATE")
                payment = self._insert_payment(
                    booking_id=invoice["booking_id"],
                    client_id=invoice["client_id"],
                    invoice_id=invoice_id, kind="other",
                    amount_cents=invoice["total_cents"],
                    currency=invoice["currency"], method=method,
                    status="paid", paid_date=self.today().isoformat(),
                    notes=f"invoice {invoice['number']}")
                updates["payment_id"] = payment["id"]
                if invoice["booking_id"] is not None:
                    # The invoice payment settles the booking, so
                    # unpaid schedule rows are offset by its amount
                    # instead of staying due on top of it.
                    self._offset_due_rows(invoice["booking_id"],
                                          invoice["total_cents"])
            if status == "void" and invoice["payment_id"]:
                payment = self.store.get("payments",
                                         invoice["payment_id"])
                if payment and payment["status"] == "paid":
                    # Voiding offsets only money still held: a manual
                    # refund already returned some/all of it, and
                    # voiding must not refund it a second time.
                    cur = invoice["currency"]
                    client_held = (
                        self._paid_cents(
                            client_id=invoice["client_id"],
                            currency=cur)
                        - self._refunded_cents(
                            client_id=invoice["client_id"],
                            currency=cur))
                    if invoice["booking_id"] is not None:
                        booking_held = (
                            self._paid_cents(
                                booking_id=invoice["booking_id"],
                                currency=cur)
                            - self._refunded_cents(
                                booking_id=invoice["booking_id"],
                                currency=cur))
                        held = min(client_held, booking_held)
                    else:
                        held = client_held
                    offset = min(payment["amount_cents"],
                                  max(0, held))
                    if offset > 0:
                        self._insert_payment(
                            booking_id=invoice["booking_id"],
                            client_id=invoice["client_id"],
                            invoice_id=invoice_id, kind="refund",
                            amount_cents=offset,
                            currency=cur, method=method,
                            status="paid",
                            paid_date=self.today().isoformat(),
                            notes=f"invoice {invoice['number']} "
                                  f"voided")
                    if invoice["booking_id"] is not None:
                        booking = self.get_booking(
                            invoice["booking_id"])
                        if booking["status"] not in (
                                "cancelled", "no-show", "archived",
                                "inquiry"):
                            self._create_deposit_schedule(
                                invoice["booking_id"])
                updates["payment_id"] = None
            self.store.update("invoices", invoice_id, updates)
            return self.get_invoice(invoice_id)

    def _offset_due_rows(self, booking_id, amount_cents):
        """Void/reduce unpaid due rows by an amount just settled."""
        priority = {"final": 0, "installment": 1, "deposit": 2,
                    "fee": 3}
        rows = self.store.all(
            "payments",
            "booking_id = ? AND status = 'due' AND kind IN "
            "('deposit', 'installment', 'final', 'fee')",
            (booking_id,))
        rows.sort(key=lambda r: (priority[r["kind"]],
                                 r["due_date"], r["id"]))
        remaining = amount_cents
        for row in rows:
            if remaining <= 0:
                break
            if row["amount_cents"] <= remaining:
                self.store.update("payments", row["id"],
                                  {"status": "void"})
                remaining -= row["amount_cents"]
            else:
                self.store.update(
                    "payments", row["id"],
                    {"amount_cents": row["amount_cents"] - remaining})
                remaining = 0

    # -- contracts / releases -------------------------------------------------------
    def add_contract(self, client_id, kind="contract", booking_id=None,
                     status="pending", signed_date="", notes=""):
        d.require_choice(kind, "kind", d.CONTRACT_KINDS)
        d.require_choice(status, "status", d.CONTRACT_STATUSES)
        with self.store.transaction():
            self.get_client(client_id)
            if booking_id is not None:
                booking = self.get_booking(booking_id)
                if booking["client_id"] != client_id:
                    raise ValidationError(
                        "booking belongs to a different client",
                        "MISMATCH")
            if status == "signed" and not signed_date:
                signed_date = self.today().isoformat()
            row_id = self.store.insert("contracts", {
                "booking_id": booking_id, "client_id": client_id,
                "kind": kind, "status": status,
                "signed_date": d.date_str(signed_date, "signed_date",
                                          required=False),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            contract = self.store.require("contracts", row_id, "contract")
            if status == "signed":
                self._sync_contract_flags(contract)
            return contract

    def _sync_contract_flags(self, contract):
        """Recompute booking/client flags from signed contracts.

        Revocation revokes: un-signing or deleting the last signed
        minor-consent contract clears the client's guardian_consent
        so the shoot gate re-arms.
        """
        kind = contract["kind"]
        if contract["booking_id"]:
            field = {"contract": "contract_signed",
                     "model-release": "model_release_signed",
                     "minor-consent": "minor_consent_signed",
                     "print-release": "print_release_signed"}[kind]
            signed = self.store.query(
                "SELECT id FROM contracts WHERE booking_id = ? "
                "AND kind = ? AND status = 'signed'",
                (contract["booking_id"], kind))
            self.store.update("bookings", contract["booking_id"],
                              {field: 1 if signed else 0})
        if kind in ("model-release", "minor-consent"):
            signed = self.store.query(
                "SELECT id FROM contracts WHERE client_id = ? "
                "AND kind = ? AND status = 'signed'",
                (contract["client_id"], kind))
            if kind == "model-release":
                self.store.update(
                    "clients", contract["client_id"],
                    {"model_release": "signed" if signed
                     else "pending"})
            else:
                self.store.update(
                    "clients", contract["client_id"],
                    {"guardian_consent": 1 if signed else 0})

    def list_contracts(self, booking_id=None, client_id=None):
        where, params = [], []
        if booking_id is not None:
            where.append("booking_id = ?")
            params.append(booking_id)
        if client_id is not None:
            where.append("client_id = ?")
            params.append(client_id)
        return self.store.all("contracts", " AND ".join(where), params,
                              order="id DESC")

    def set_contract_status(self, contract_id, status, signed_date=None):
        d.require_choice(status, "status", d.CONTRACT_STATUSES)
        with self.store.transaction():
            contract = self.store.require("contracts", contract_id,
                                          "contract")
            updates = {"status": status}
            if status == "signed":
                updates["signed_date"] = (
                    d.parse_date(signed_date, required=False)
                    or self.today()).isoformat()
            self.store.update("contracts", contract_id, updates)
            contract = self.store.require("contracts", contract_id,
                                          "contract")
            self._sync_contract_flags(contract)
            return contract

    def delete_contract(self, contract_id):
        with self.store.transaction():
            contract = self.store.require("contracts", contract_id,
                                          "contract")
            self.store.delete("contracts", contract_id)
            self._sync_contract_flags(contract)
        return {"deleted": contract_id}

    def sign_booking_flags(self, booking_id, contract=None,
                           model_release=None, minor_consent=None,
                           print_release=None):
        """Direct flag convenience (creates contract rows to match)."""
        with self.store.transaction():
            booking = self.get_booking(booking_id)
            for kind, flag in (("contract", contract),
                               ("model-release", model_release),
                               ("minor-consent", minor_consent),
                               ("print-release", print_release)):
                if flag is None:
                    continue
                if flag:
                    self.add_contract(booking["client_id"], kind=kind,
                                      booking_id=booking_id,
                                      status="signed")
                else:
                    for row in self.store.all(
                            "contracts",
                            "booking_id = ? AND kind = ? AND status = "
                            "'signed'", (booking_id, kind)):
                        self.set_contract_status(row["id"], "pending")
            return self.get_booking(booking_id)


    # -- second shooters / staff assignments -------------------------------
    def _assignment_view(self, row):
        view = dict(row)
        hourly = d.div_round_half_up(
            row["hourly_rate_cents"] * row["hours_minutes"], 60)
        view["pay_cents"] = row["flat_fee_cents"] + hourly
        return view

    def _check_person_staff_assignments(self, candidate,
                                        photographer_id,
                                        exclude_booking_id=None):
        """Candidate lead must not be second shooter elsewhere."""
        start, end = self._absolute_window(candidate)
        shoot = d.parse_date(candidate["shoot_date"], "shoot_date")
        low = (shoot - timedelta(days=2)).isoformat()
        high = (shoot + timedelta(days=2)).isoformat()
        rows = self.store.query(
            "SELECT b.* FROM booking_staff bs JOIN bookings b "
            "ON b.id = bs.booking_id WHERE bs.photographer_id = ? "
            "AND bs.status IN ('assigned', 'confirmed', 'completed') "
            "AND b.shoot_date BETWEEN ? AND ? AND b.status IN "
            f"({','.join('?' for _ in d.BLOCKING_STATUSES)})",
            (photographer_id, low, high, *d.BLOCKING_STATUSES))
        for other in rows:
            if exclude_booking_id is not None \
                    and other["id"] == exclude_booking_id:
                continue
            o_start, o_end = self._absolute_window(other)
            if start < o_end and o_start < end:
                person = self.get_photographer(photographer_id)
                raise ConflictError(
                    f"{person['name']} is already assigned to booking "
                    f"{other['id']} at that time", "DOUBLE_BOOKED")

    def _check_staff_conflict(self, booking, photographer_id,
                              exclude_assignment=None):
        """A person cannot shoot/assist two overlapping bookings."""
        if booking.get("photographer_id") == photographer_id:
            raise ValidationError(
                "the lead photographer does not need an assignment",
                "MISMATCH")
        if booking["status"] not in d.BLOCKING_STATUSES \
                or not booking["shoot_date"]:
            return
        person = self.get_photographer(photographer_id)
        if not person["active"]:
            raise ConflictError("photographer is inactive", "INACTIVE")
        self._check_time_off(person, booking)
        start, end = self._absolute_window(booking)
        for other in self._nearby_blocking_bookings(
                booking["shoot_date"]):
            if other["id"] == booking.get("id"):
                continue
            o_start, o_end = self._absolute_window(other)
            if start >= o_end or o_start >= end:
                continue
            if other["photographer_id"] == photographer_id:
                raise ConflictError(
                    f"{person['name']} is the photographer on booking "
                    f"{other['id']} at that time", "DOUBLE_BOOKED")
            links = self.store.query(
                "SELECT id FROM booking_staff WHERE booking_id = ? AND "
                "photographer_id = ? AND status IN "
                "('assigned', 'confirmed', 'completed')",
                (other["id"], photographer_id))
            if any(link["id"] != exclude_assignment for link in links):
                raise ConflictError(
                    f"{person['name']} is already assigned to booking "
                    f"{other['id']} at that time", "DOUBLE_BOOKED")

    def assign_staff(self, booking_id, photographer_id,
                     role="second-shooter", flat_fee_cents=0,
                     hourly_rate_cents=0, hours_minutes=None, notes=""):
        with self.store.transaction():
            booking = self.get_booking(booking_id)
            if booking["status"] in ("cancelled", "no-show", "archived"):
                raise ConflictError(
                    f"cannot assign staff to a {booking['status']} "
                    "booking", "STATE")
            if booking["photographer_id"] == photographer_id:
                raise ValidationError(
                    "the lead photographer does not need an assignment",
                    "MISMATCH")
            self.get_photographer(photographer_id)
            duplicate = self.store.query(
                "SELECT id FROM booking_staff WHERE booking_id = ? AND "
                "photographer_id = ? AND status != 'cancelled'",
                (booking_id, photographer_id))
            if duplicate:
                raise ConflictError(
                    "photographer already assigned to this booking",
                    "CONFLICT")
            self._check_staff_conflict(booking, photographer_id)
            if hours_minutes is None:
                hours_minutes = booking["duration_min"]
            row_id = self.store.insert("booking_staff", {
                "booking_id": booking_id,
                "photographer_id": photographer_id,
                "role": d.require_choice(role, "role", d.STAFF_ROLES),
                "status": "assigned",
                "flat_fee_cents": d.require_money(flat_fee_cents,
                                                 "flat_fee_cents"),
                "hourly_rate_cents": d.require_money(
                    hourly_rate_cents, "hourly_rate_cents"),
                "hours_minutes": d.require_int(hours_minutes,
                                               "hours_minutes", 0, 100000),
                "currency": booking["currency"],
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self._assignment_view(
                self.store.require("booking_staff", row_id, "assignment"))

    def list_assignments(self, booking_id=None, photographer_id=None,
                         status=None):
        where, params = [], []
        if booking_id is not None:
            where.append("booking_id = ?"); params.append(booking_id)
        if photographer_id is not None:
            where.append("photographer_id = ?")
            params.append(photographer_id)
        if status:
            d.require_choice(status, "status", d.ASSIGNMENT_STATUSES)
            where.append("status = ?"); params.append(status)
        rows = self.store.all("booking_staff", " AND ".join(where),
                              params, order="booking_id, id")
        names = {row["id"]: row["name"]
                 for row in self.store.all("photographers")}
        result = []
        for row in rows:
            view = self._assignment_view(row)
            view["photographer_name"] = names.get(
                row["photographer_id"], "")
            result.append(view)
        return result

    def update_assignment(self, assignment_id, **values):
        updates = _clean_updates(
            values, ("role", "status", "flat_fee_cents",
                     "hourly_rate_cents", "hours_minutes", "notes"))
        with self.store.transaction():
            row = self.store.require("booking_staff", assignment_id,
                                     "assignment")
            if row["status"] == "paid" and updates:
                raise ConflictError(
                    "a paid assignment is history and cannot be edited",
                    "STATE")
            if row["status"] == "cancelled" and updates and not (
                    set(updates) == {"status"}
                    and updates["status"] == "cancelled"):
                raise ConflictError(
                    "a cancelled assignment is final", "STATE")
            cleaned = {}
            for key, value in updates.items():
                if key == "role":
                    cleaned[key] = d.require_choice(value, key,
                                                    d.STAFF_ROLES)
                elif key == "status":
                    cleaned[key] = d.require_choice(
                        value, key, d.ASSIGNMENT_STATUSES)
                elif key in ("flat_fee_cents", "hourly_rate_cents"):
                    cleaned[key] = d.require_money(value, key)
                elif key == "hours_minutes":
                    cleaned[key] = d.require_int(value, key, 0, 100000)
                else:
                    cleaned[key] = d.optional_text(value, key)
            if cleaned.get("status") in ("assigned", "confirmed",
                                         "completed"):
                booking = self.get_booking(row["booking_id"])
                self._check_staff_conflict(
                    booking, row["photographer_id"],
                    exclude_assignment=assignment_id)
            self.store.update("booking_staff", assignment_id, cleaned)
            return self._assignment_view(self.store.require(
                "booking_staff", assignment_id, "assignment"))

    def delete_assignment(self, assignment_id):
        with self.store.transaction():
            row = self.store.require("booking_staff", assignment_id,
                                     "assignment")
            if row["status"] == "paid":
                raise ConflictError(
                    "a paid assignment cannot be deleted", "STATE")
            self.store.delete("booking_staff", assignment_id)
        return {"deleted": assignment_id}

    def staff_payroll(self, date_from="", date_to=""):
        """Assignment pay owed per person/currency (cancelled excluded).

        ``owed_cents`` is completed-but-unpaid work; ``paid_cents`` is
        already settled. Date range filters on the shoot date.
        """
        where = ["bs.status != 'cancelled'"]
        params = []
        if date_from:
            where.append("b.shoot_date >= ?")
            params.append(d.date_str(date_from, "date_from"))
        if date_to:
            where.append("b.shoot_date <= ?")
            params.append(d.date_str(date_to, "date_to"))
        rows = self.store.query(
            "SELECT bs.*, b.status AS booking_status, "
            "ph.name AS photographer FROM booking_staff bs "
            "JOIN bookings b ON b.id = bs.booking_id JOIN photographers "
            "ph ON ph.id = bs.photographer_id WHERE "
            + " AND ".join(where), params)
        result = {}
        for row in rows:
            # No scheduled/owed pay for cancelled/no-show shoots;
            # money actually paid before cancellation stays history.
            if row["booking_status"] in ("cancelled", "no-show") \
                    and row["status"] != "paid":
                continue
            key = (row["photographer_id"], row["currency"])
            entry = result.setdefault(key, {
                "photographer_id": row["photographer_id"],
                "photographer": row["photographer"],
                "currency": row["currency"], "assignments": 0,
                "scheduled_cents": 0, "owed_cents": 0, "paid_cents": 0})
            pay = self._assignment_view(row)["pay_cents"]
            entry["assignments"] += 1
            if row["status"] in ("assigned", "confirmed"):
                entry["scheduled_cents"] += pay
            elif row["status"] == "completed":
                entry["owed_cents"] += pay
            elif row["status"] == "paid":
                entry["paid_cents"] += pay
        return sorted(result.values(),
                      key=lambda e: (e["photographer"], e["currency"]))

    # -- expenses ------------------------------------------------------------
    def add_expense(self, category, amount_cents, expense_date=None,
                    description="", vendor="", booking_id=None,
                    photographer_id=None, currency=None, vat_bps=0,
                    receipt_ref="", notes=""):
        amount = d.require_money(amount_cents, "amount_cents", minimum=1)
        with self.store.transaction():
            booking = None
            if booking_id is not None:
                booking = self.get_booking(booking_id)
            if photographer_id is not None:
                self.get_photographer(photographer_id)
            cur = currency or (booking["currency"] if booking
                               else self.settings()["currency"])
            cur = d.validate_currency(cur)
            if booking is not None and cur != booking["currency"]:
                raise ValidationError(
                    "expense currency must match the booking currency",
                    "CURRENCY")
            row_id = self.store.insert("expenses", {
                "booking_id": booking_id,
                "photographer_id": photographer_id,
                "category": d.require_choice(category, "category",
                                             d.EXPENSE_CATEGORIES),
                "description": d.optional_text(description,
                                               "description", 500),
                "vendor": d.optional_text(vendor, "vendor", 200),
                "amount_cents": amount,
                "vat_bps": d.require_int(vat_bps, "vat_bps", 0, 10000),
                "currency": d.validate_currency(cur),
                "expense_date": (d.parse_date(expense_date, required=False)
                                 or self.today()).isoformat(),
                "receipt_ref": d.optional_text(receipt_ref,
                                               "receipt_ref", 200),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self._expense_view(
                self.store.require("expenses", row_id, "expense"))

    def _expense_view(self, row):
        view = dict(row)
        net, vat = d.vat_split(row["amount_cents"], row["vat_bps"])
        view["net_cents"] = net
        view["vat_cents"] = vat
        return view

    def list_expenses(self, category=None, booking_id=None,
                      date_from="", date_to=""):
        where, params = [], []
        if category:
            d.require_choice(category, "category", d.EXPENSE_CATEGORIES)
            where.append("category = ?"); params.append(category)
        if booking_id is not None:
            where.append("booking_id = ?"); params.append(booking_id)
        if date_from:
            where.append("expense_date >= ?")
            params.append(d.date_str(date_from, "date_from"))
        if date_to:
            where.append("expense_date <= ?")
            params.append(d.date_str(date_to, "date_to"))
        return [self._expense_view(row) for row in self.store.all(
            "expenses", " AND ".join(where), params,
            order="expense_date, id")]

    def update_expense(self, expense_id, **values):
        updates = _clean_updates(
            values, ("category", "description", "vendor", "amount_cents",
                     "vat_bps", "expense_date", "receipt_ref", "notes",
                     "booking_id", "photographer_id"))
        with self.store.transaction():
            expense = self.store.require("expenses", expense_id,
                                         "expense")
            cleaned = {}
            for key, value in updates.items():
                if key == "category":
                    cleaned[key] = d.require_choice(
                        value, key, d.EXPENSE_CATEGORIES)
                elif key == "amount_cents":
                    cleaned[key] = d.require_money(value, key, minimum=1)
                elif key == "vat_bps":
                    cleaned[key] = d.require_int(value, key, 0, 10000)
                elif key == "expense_date":
                    cleaned[key] = d.date_str(value, key)
                elif key == "booking_id":
                    if value is not None:
                        booking = self.get_booking(value)
                        if booking["currency"] != expense["currency"]:
                            raise ValidationError(
                                "expense currency must match the "
                                "booking currency", "CURRENCY")
                    cleaned[key] = value
                elif key == "photographer_id":
                    if value is not None:
                        self.get_photographer(value)
                    cleaned[key] = value
                else:
                    cleaned[key] = d.optional_text(value, key, 500)
            self.store.update("expenses", expense_id, cleaned)
            return self._expense_view(
                self.store.require("expenses", expense_id, "expense"))

    def delete_expense(self, expense_id):
        with self.store.transaction():
            self.store.require("expenses", expense_id, "expense")
            self.store.delete("expenses", expense_id)
        return {"deleted": expense_id}

    # -- payroll ----------------------------------------------------------------------
    def payroll(self, date_from="", date_to=""):
        """Commission on collected money, refund clawback, by currency.

        Commission is earned on paid non-refund payments tied to a
        booking with a photographer (tips excluded), minus the same
        percent of refunds on that booking. Grouped per photographer
        and currency; never summed across currencies.
        """
        where = ["p.status = 'paid'", "b.photographer_id IS NOT NULL"]
        params = []
        if date_from:
            where.append("p.paid_date >= ?")
            params.append(d.date_str(date_from, "date_from"))
        if date_to:
            where.append("p.paid_date <= ?")
            params.append(d.date_str(date_to, "date_to"))
        rows = self.store.query(
            "SELECT p.kind, p.amount_cents, p.currency, p.booking_id, "
            "p.invoice_id, "
            "b.photographer_id, ph.name AS photographer, "
            "ph.commission_bps FROM payments p JOIN bookings b ON "
            "b.id = p.booking_id JOIN photographers ph ON "
            "ph.id = b.photographer_id WHERE " + " AND ".join(where),
            params)
        result = {}
        for row in rows:
            # Gift-card redemptions / invoice payments settle the
            # booking with money counted at sale/invoice level;
            # commission must not be earned on it twice.
            if _is_double_counted_payment(row):
                continue
            key = (row["photographer_id"], row["currency"])
            entry = result.setdefault(key, {
                "photographer_id": row["photographer_id"],
                "photographer": row["photographer"],
                "currency": row["currency"],
                "commission_bps": row["commission_bps"],
                "collected_cents": 0, "refunded_cents": 0,
                "tips_cents": 0, "commission_cents": 0})
            if row["kind"] == "refund":
                entry["refunded_cents"] += row["amount_cents"]
            elif row["kind"] == "tip":
                entry["tips_cents"] += row["amount_cents"]
            else:
                entry["collected_cents"] += row["amount_cents"]
        for entry in result.values():
            net = entry["collected_cents"] - entry["refunded_cents"]
            entry["net_collected_cents"] = net
            entry["commission_cents"] = d.bps_of(
                net, entry["commission_bps"]) if net > 0 else 0
            entry["total_due_cents"] = entry["commission_cents"] \
                + entry["tips_cents"]
        return sorted(result.values(),
                      key=lambda e: (e["photographer"], e["currency"]))
