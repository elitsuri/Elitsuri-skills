"""Business logic for BarberDesk Pro.

Every rule that can lose money or double-book a chair lives here, not
in the store: conflict-safe scheduling (barber + chair, buffers
included), license / sanitation / chemical-consent blocking, deposits
with late-cancel and no-show forfeiture, membership credits, integer
cent money with VAT, gift cards, refunds capped at what was paid, and
commission payroll on collected money only.

Payroll rule (documented for the shop owner): commission is earned on
money actually collected, allocated across *all* invoice lines
(including the negative membership-credit line, so a membership-
covered service earns no commission and commissionable pay can never
exceed the money collected for that invoice), net of VAT and
discount. Payments count in the period received; refunds count as a
clawback in the period the refund was issued, so a refund after
payroll was paid out shows up as negative commission/tips in the
refund period instead of rewriting the earlier period. Tips are
never commissionable and are paid out in full. Late-cancel / no-show
fees are excluded from commission unless the commission_on_fees
setting is on; retail lines are excluded unless commission_on_retail
is on. Deposits applied to an invoice count as collected when
applied; forfeited deposits follow the fee rule.

Membership rule: one credit is burned exactly once per appointment.
Redeeming before completion debits the credit then; completing does
not debit again. Cancelling, marking no-show, or voiding the invoice
restores the credit (ledger kind "restore").
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

from .domain import (
    ACTIVE_APPOINTMENT_STATUSES, CHAIR_TYPES, DEFAULT_SETTINGS,
    EXTERNAL_PAYMENT_METHODS, MEMBERSHIP_STATUSES, PATCH_RESULTS,
    PLAN_TYPES, PRODUCT_CATEGORIES, SANITATION_METHODS,
    SERVICE_CATEGORIES, SETTING_INT_RANGES, SETTING_TEXT_KEYS, SPECIALTIES,
    WEEKDAYS, age_on, bps_of, csv_items, date_str, optional_int,
    optional_text, parse_csv_list, parse_date, parse_datetime, percent_of,
    require_bool, require_int, require_text, scheduled_minutes,
    valid_email, validate_working_hours, within_working_hours,
)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class BarberService:
    def __init__(self, db_path="barberdesk.db", clock=None, store=None):
        self.store = store or Store(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def now(self):
        current = self._clock()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return current

    def today(self):
        return self.now().date()

    def close(self):
        self.store.close()

    # -- settings -----------------------------------------------------
    def get_settings(self):
        merged = dict(DEFAULT_SETTINGS)
        merged.update(self.store.settings())
        return merged

    def setting_int(self, key):
        try:
            return int(self.get_settings().get(key, "0"))
        except (TypeError, ValueError):
            return int(DEFAULT_SETTINGS.get(key, "0"))

    def set_setting(self, key, value):
        if key in SETTING_TEXT_KEYS:
            text = require_text(value, key, 120)
            self.store.set_setting(key, text)
            return {key: text}
        if key not in SETTING_INT_RANGES:
            raise ValidationError(f"unknown setting {key!r}")
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            value = int(value)
        low, high = SETTING_INT_RANGES[key]
        value = require_int(value, key, low, high)
        self.store.set_setting(key, str(value))
        return {key: str(value)}

    # -- helpers ------------------------------------------------------
    def _get_or_404(self, table, row_id, label):
        require_int(row_id, f"{label}_id", 1)
        row = self.store.get(table, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found")
        return row

    def _stamp(self):
        return self.now().isoformat()

    @staticmethod
    def _bool_int(value, field):
        return 1 if require_bool(value, field) else 0

    @staticmethod
    def _reject_unknown(fields, allowed):
        unknown = sorted(set(fields) - set(allowed))
        if unknown:
            raise ValidationError(f"unknown fields: {', '.join(unknown)}")

    # -- clients ------------------------------------------------------
    def _validate_client(self, values, existing=None):
        merged = dict(existing or {})
        merged.update(values)
        dob = parse_date(merged.get("date_of_birth", ""), "date_of_birth")
        if dob and dob > self.today():
            raise ValidationError("date_of_birth cannot be in the future")
        age = age_on(dob, self.today())
        is_minor = bool(merged.get("is_minor")) or (age is not None and age < 16)
        if is_minor:
            if not str(merged.get("guardian_name", "")).strip():
                raise ValidationError(
                    "clients under 16 require a guardian name")
            if not str(merged.get("guardian_phone", "")).strip():
                raise ValidationError(
                    "clients under 16 require a guardian phone")
        if merged.get("preferred_barber_id"):
            self._get_or_404("barbers", merged["preferred_barber_id"],
                             "barber")
        signed = parse_date(merged.get("consent_signed_on", ""),
                            "consent_signed_on")
        expires = parse_date(merged.get("consent_expires_on", ""),
                             "consent_expires_on")
        if signed and signed > self.today():
            raise ValidationError("consent cannot be signed in the future")
        if signed and expires and expires < signed:
            raise ValidationError("consent_expires_on is before signing")
        return is_minor

    def add_client(self, name, email="", phone="", date_of_birth="",
                   preferred_barber_id=None, style_notes="", allergies="",
                   is_minor=False, guardian_name="", guardian_phone="",
                   consent_signed_on="", notes=""):
        values = {
            "name": require_text(name, "name", 200),
            "email": valid_email(email),
            "phone": optional_text(phone, "phone", 40),
            "date_of_birth": date_str(date_of_birth, "date_of_birth"),
            "preferred_barber_id": optional_int(
                preferred_barber_id, "preferred_barber_id", 1),
            "style_notes": optional_text(style_notes, "style_notes"),
            "allergies": optional_text(allergies, "allergies"),
            "is_minor": self._bool_int(is_minor, "is_minor"),
            "guardian_name": optional_text(guardian_name, "guardian_name", 200),
            "guardian_phone": optional_text(guardian_phone, "guardian_phone", 40),
            "consent_signed_on": date_str(consent_signed_on,
                                          "consent_signed_on"),
            "consent_expires_on": "",
            "notes": optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        if values["consent_signed_on"]:
            signed = parse_date(values["consent_signed_on"], "consent")
            values["consent_expires_on"] = (
                signed + timedelta(
                    days=self.setting_int("consent_valid_days"))).isoformat()
        values["is_minor"] = 1 if self._validate_client(values) else 0
        with self.store.transaction():
            row_id = self.store.insert("clients", values)
        return self.store.get("clients", row_id)

    _CLIENT_FIELDS = ("name", "email", "phone", "date_of_birth",
                      "preferred_barber_id", "style_notes", "allergies",
                      "is_minor", "guardian_name", "guardian_phone", "notes",
                      "active")

    def update_client(self, client_id, **fields):
        self._reject_unknown(fields, self._CLIENT_FIELDS)
        existing = self._get_or_404("clients", client_id, "client")
        values = {}
        for key, value in fields.items():
            if key == "name":
                values[key] = require_text(value, key, 200)
            elif key == "email":
                values[key] = valid_email(value)
            elif key == "date_of_birth":
                values[key] = date_str(value, key)
            elif key == "preferred_barber_id":
                values[key] = optional_int(value, key, 1)
            elif key in ("is_minor", "active"):
                values[key] = self._bool_int(value, key)
            else:
                values[key] = optional_text(value, key)
        merged = dict(existing)
        merged.update(values)
        values["is_minor"] = 1 if self._validate_client(merged) else 0
        with self.store.transaction():
            self.store.update("clients", client_id, values)
        return self.store.get("clients", client_id)

    def sign_consent(self, client_id, signed_on=None):
        self._get_or_404("clients", client_id, "client")
        signed = parse_date(signed_on, "signed_on") or self.today()
        if signed > self.today():
            raise ValidationError("consent cannot be signed in the future")
        expires = signed + timedelta(
            days=self.setting_int("consent_valid_days"))
        with self.store.transaction():
            self.store.update("clients", client_id, {
                "consent_signed_on": signed.isoformat(),
                "consent_expires_on": expires.isoformat()})
        return self.store.get("clients", client_id)

    def client_age(self, client, on=None):
        dob = parse_date(client.get("date_of_birth", ""), "date_of_birth")
        return age_on(dob, on or self.today())

    def consent_valid(self, client, on=None):
        on = on or self.today()
        signed = parse_date(client.get("consent_signed_on", ""), "consent")
        expires = parse_date(client.get("consent_expires_on", ""), "consent")
        return bool(signed and expires and signed <= on <= expires)

    def client_flagged_no_show(self, client):
        return (client["no_show_count"]
                >= self.setting_int("no_show_flag_threshold"))

    def add_patch_test(self, client_id, substance, tested_on=None,
                       result="pending", notes=""):
        self._get_or_404("clients", client_id, "client")
        if result not in PATCH_RESULTS:
            raise ValidationError(f"result must be one of {PATCH_RESULTS}")
        tested = parse_date(tested_on, "tested_on") or self.today()
        if tested > self.today():
            raise ValidationError("patch test cannot be in the future")
        expires = tested + timedelta(
            days=self.setting_int("patch_test_valid_days"))
        with self.store.transaction():
            row_id = self.store.insert("patch_tests", {
                "client_id": client_id,
                "substance": require_text(substance, "substance", 120).lower(),
                "tested_on": tested.isoformat(), "result": result,
                "expires_on": expires.isoformat(),
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self.store.get("patch_tests", row_id)

    def patch_test_status(self, client_id, substance, on=None):
        """Latest test for a substance: valid only if passed & unexpired."""
        on = on or self.today()
        rows = self.store.all(
            "patch_tests", "client_id=? AND substance=?",
            (client_id, (substance or "").strip().lower()),
            order="tested_on DESC, id DESC")
        if not rows:
            return {"status": "missing", "valid": False, "test": None}
        latest = rows[0]
        expires = parse_date(latest["expires_on"], "expires_on")
        valid = latest["result"] == "pass" and bool(expires and expires >= on)
        status = ("valid" if valid else
                  "failed" if latest["result"] == "fail" else
                  "pending" if latest["result"] == "pending" else "expired")
        return {"status": status, "valid": valid, "test": latest}

    def check_client_eligible(self, client, service, on=None):
        on = on or self.today()
        if not client["active"]:
            raise ValidationError("client is inactive")
        age = self.client_age(client, on)
        if (age is not None and age < 16) or client["is_minor"]:
            if not client["guardian_name"] or not client["guardian_phone"]:
                raise ValidationError(
                    "clients under 16 require guardian contact details")
        # Category "color" is always chemical, even if a restored or
        # hand-edited row has chemical=0 (defense in depth).
        chemical = bool(service["chemical"]) or \
            service["category"] == "color"
        if chemical:
            if client["is_minor"] or (age is not None and age < 16):
                raise ValidationError(
                    "chemical services are not offered under 16")
            if not self.consent_valid(client, on):
                raise ValidationError(
                    "chemical service requires a valid signed consent "
                    "(missing or expired)")
            substance = service["chemical_type"] or "chemical"
            status = self.patch_test_status(client["id"], substance, on)
            if not status["valid"]:
                raise ValidationError(
                    f"chemical service requires a passed patch test for "
                    f"{substance!r} within validity (status: "
                    f"{status['status']})")
        if client["allergies"] and chemical:
            allergy = client["allergies"].lower()
            substance = (service["chemical_type"] or "").lower()
            # Match the full substance and each token of it, so
            # "PPD allergy" blocks a "ppd-dye" service.
            tokens = [substance] + [t for t in
                                    re.split(r"[^a-z0-9]+", substance)
                                    if len(t) >= 3]
            if substance and any(t and t in allergy for t in tokens):
                raise ValidationError(
                    "client allergy list mentions this chemical; "
                    "manager review required before booking")

    # -- barbers ------------------------------------------------------
    def add_barber(self, name, email="", phone="", specialties="",
                   license_number="", license_expires_on="",
                   commission_bps=0, hourly_base_cents=0,
                   working_hours=None, notes=""):
        hours = validate_working_hours(working_hours)
        values = {
            "name": require_text(name, "name", 200),
            "email": valid_email(email),
            "phone": optional_text(phone, "phone", 40),
            "specialties": parse_csv_list(specialties, "specialties",
                                          SPECIALTIES),
            "license_number": optional_text(license_number,
                                            "license_number", 80),
            "license_expires_on": date_str(license_expires_on,
                                           "license_expires_on"),
            "commission_bps": require_int(commission_bps, "commission_bps",
                                          0, 10000),
            "hourly_base_cents": require_int(hourly_base_cents,
                                             "hourly_base_cents", 0),
            "working_hours": json.dumps(hours),
            "notes": optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("barbers", values)
        return self.store.get("barbers", row_id)

    _BARBER_FIELDS = ("name", "email", "phone", "specialties",
                      "license_number", "license_expires_on",
                      "commission_bps", "hourly_base_cents",
                      "working_hours", "notes", "active")

    def update_barber(self, barber_id, **fields):
        self._reject_unknown(fields, self._BARBER_FIELDS)
        self._get_or_404("barbers", barber_id, "barber")
        values = {}
        for key, value in fields.items():
            if key == "name":
                values[key] = require_text(value, key, 200)
            elif key == "email":
                values[key] = valid_email(value)
            elif key == "specialties":
                values[key] = parse_csv_list(value, key, SPECIALTIES)
            elif key == "license_expires_on":
                values[key] = date_str(value, key)
            elif key == "commission_bps":
                values[key] = require_int(value, key, 0, 10000)
            elif key == "hourly_base_cents":
                values[key] = require_int(value, key, 0)
            elif key == "working_hours":
                values[key] = json.dumps(validate_working_hours(value))
            elif key == "active":
                values[key] = self._bool_int(value, key)
            else:
                values[key] = optional_text(value, key)
        with self.store.transaction():
            self.store.update("barbers", barber_id, values)
        return self.store.get("barbers", barber_id)

    def barber_hours(self, barber):
        # Fail closed: corrupt stored hours must block booking, not
        # silently mean "not configured" (which allows everything).
        try:
            return validate_working_hours(
                json.loads(barber.get("working_hours") or "{}"))
        except (ValueError, ValidationError):
            raise ValidationError(
                "barber working_hours data is corrupt; fix the barber "
                "record before booking") from None

    def check_barber_active_license(self, barber, on=None):
        """Active + license check used at booking, check-in, start
        and completion (a barber deactivated or whose license lapses
        after booking must not keep working)."""
        if not barber["active"]:
            raise ValidationError("barber is inactive")
        expires = parse_date(barber["license_expires_on"], "license")
        if not expires:
            raise ValidationError(
                "barber has no license expiry on file; booking blocked")
        if expires < (on or self.today()):
            raise ValidationError(
                f"barber license expired on {expires}; booking blocked")

    def add_time_off(self, barber_id, starts_on, ends_on, reason=""):
        self._get_or_404("barbers", barber_id, "barber")
        start = parse_date(starts_on, "starts_on")
        end = parse_date(ends_on, "ends_on")
        if not start or not end:
            raise ValidationError("starts_on and ends_on are required")
        if end < start:
            raise ValidationError("ends_on is before starts_on")
        clash = self.store.all(
            "appointments",
            "barber_id=? AND status IN ('booked','checked_in','in_service')",
            (barber_id,))
        for appt in clash:
            day = parse_datetime(appt["starts_at"]).date()
            if start <= day <= end:
                raise ConflictError(
                    f"barber has appointment {appt['id']} on {day} inside "
                    f"the requested time off; reschedule it first")
        with self.store.transaction():
            row_id = self.store.insert("barber_time_off", {
                "barber_id": barber_id, "starts_on": start.isoformat(),
                "ends_on": end.isoformat(),
                "reason": optional_text(reason, "reason"),
                "created_at": self._stamp()})
        return self.store.get("barber_time_off", row_id)

    def barber_days_off(self, barber_id):
        days = set()
        for row in self.store.all("barber_time_off", "barber_id=?",
                                  (barber_id,)):
            current = parse_date(row["starts_on"], "starts_on")
            end = parse_date(row["ends_on"], "ends_on")
            while current and end and current <= end:
                days.add(current)
                current += timedelta(days=1)
        return days

    def check_barber_eligible(self, barber, service, starts, ends):
        self.check_barber_active_license(barber, starts.date())
        needed = service["required_specialty"]
        if needed and needed not in csv_items(barber["specialties"]):
            raise ValidationError(
                f"service requires specialty {needed!r} which this "
                f"barber does not have")
        days_off = self.barber_days_off(barber["id"])
        # An appointment crossing midnight into a day off is blocked
        # too (ending exactly at midnight does not touch the next day).
        last_day = ends.date()
        if ends.time().isoformat() == "00:00:00" and ends > starts:
            last_day -= timedelta(days=1)
        day = starts.date()
        while day <= last_day:
            if day in days_off:
                raise ConflictError("barber is off that day")
            day += timedelta(days=1)
        if not within_working_hours(self.barber_hours(barber), starts, ends):
            raise ConflictError(
                "appointment is outside the barber's working hours")

    # -- chairs & sanitation ------------------------------------------
    def add_chair(self, name, chair_type="standard", notes=""):
        if chair_type not in CHAIR_TYPES:
            raise ValidationError(f"chair_type must be one of {CHAIR_TYPES}")
        with self.store.transaction():
            row_id = self.store.insert("chairs", {
                "name": require_text(name, "name", 120),
                "chair_type": chair_type,
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self.store.get("chairs", row_id)

    def update_chair(self, chair_id, **fields):
        self._reject_unknown(fields, ("name", "chair_type",
                                      "out_of_service", "notes", "active"))
        self._get_or_404("chairs", chair_id, "chair")
        values = {}
        for key, value in fields.items():
            if key == "name":
                values[key] = require_text(value, key, 120)
            elif key == "chair_type":
                if value not in CHAIR_TYPES:
                    raise ValidationError(
                        f"chair_type must be one of {CHAIR_TYPES}")
                values[key] = value
            elif key in ("out_of_service", "active"):
                values[key] = self._bool_int(value, key)
            else:
                values[key] = optional_text(value, key)
        with self.store.transaction():
            self.store.update("chairs", chair_id, values)
        return self.store.get("chairs", chair_id)

    def log_sanitation(self, chair_id, performed_at=None,
                       method="disinfectant", performed_by="", notes=""):
        self._get_or_404("chairs", chair_id, "chair")
        if method not in SANITATION_METHODS:
            raise ValidationError(f"method must be one of {SANITATION_METHODS}")
        performed = (parse_datetime(performed_at, "performed_at")
                     if performed_at else self.now())
        if performed > self.now() + timedelta(minutes=5):
            raise ValidationError("sanitation cannot be logged in the future")
        with self.store.transaction():
            row_id = self.store.insert("sanitation_logs", {
                "chair_id": chair_id, "performed_at": performed.isoformat(),
                "method": method,
                "performed_by": optional_text(performed_by, "performed_by", 120),
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self.store.get("sanitation_logs", row_id)

    def chair_sanitation(self, chair_id, at=None):
        """Sanitation state at a moment: fresh within the configured age."""
        at = at or self.now()
        rows = self.store.all("sanitation_logs", "chair_id=?", (chair_id,),
                              order="performed_at DESC, id DESC")
        max_age = timedelta(hours=self.setting_int("sanitation_max_hours"))
        last = None
        for row in rows:
            performed = parse_datetime(row["performed_at"])
            if performed <= at:
                last = performed
                break
        if last is None:
            return {"fresh": False, "last_at": "", "age_hours": None,
                    "overdue": True}
        age = at - last
        return {"fresh": age <= max_age, "last_at": last.isoformat(),
                "age_hours": round(age.total_seconds() / 3600, 2),
                "overdue": age > max_age}

    def check_chair_usable(self, chair, service, starts, for_booking=True):
        if not chair["active"]:
            raise ValidationError("chair is inactive")
        if chair["out_of_service"]:
            raise ConflictError("chair is out of service")
        needed = service["requires_chair_type"]
        if needed and chair["chair_type"] != needed:
            raise ValidationError(
                f"service requires a {needed} station, not "
                f"{chair['chair_type']}")
        # Booking rule: a chair whose sanitation is overdue *now*
        # cannot take new bookings until disinfection is logged.
        # Check-in/start re-check freshness at the actual moment of
        # check-in/start (now), never at the scheduled start time:
        # a late check-in days after the appointment must not pass
        # on a stale log, and an early check-in must not be blocked
        # by a log that is still fresh now.
        state = self.chair_sanitation(chair["id"], self.now())
        if not state["fresh"]:
            raise ConflictError(
                "chair sanitation is overdue (last disinfection "
                f"{state['last_at'] or 'never'}); log sanitation first")

    # -- services catalog ----------------------------------------------
    def add_service(self, name, category="cut", duration_minutes=30,
                    buffer_minutes=5, price_cents=0, requires_chair_type="",
                    chemical=False, chemical_type="",
                    required_specialty="", deposit_percent=None, notes=""):
        if category not in SERVICE_CATEGORIES:
            raise ValidationError(
                f"category must be one of {SERVICE_CATEGORIES}")
        if requires_chair_type and requires_chair_type not in CHAIR_TYPES:
            raise ValidationError(
                f"requires_chair_type must be one of {CHAIR_TYPES}")
        if required_specialty and required_specialty not in SPECIALTIES:
            raise ValidationError(
                f"required_specialty must be one of {SPECIALTIES}")
        chemical = require_bool(chemical, "chemical")
        if category == "color":
            chemical = True
        values = {
            "name": require_text(name, "name", 200),
            "category": category,
            "duration_minutes": require_int(duration_minutes,
                                            "duration_minutes", 5, 12 * 60),
            "buffer_minutes": require_int(buffer_minutes, "buffer_minutes",
                                          0, 240),
            "price_cents": require_int(price_cents, "price_cents", 0),
            "requires_chair_type": requires_chair_type,
            "chemical": 1 if chemical else 0,
            "chemical_type": optional_text(chemical_type, "chemical_type",
                                           80).lower(),
            "required_specialty": required_specialty,
            "deposit_percent": optional_int(deposit_percent,
                                            "deposit_percent", 0, 100),
            "notes": optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        if values["chemical"] and not values["chemical_type"]:
            values["chemical_type"] = "chemical"
        with self.store.transaction():
            row_id = self.store.insert("services", values)
        return self.store.get("services", row_id)

    _SERVICE_FIELDS = ("name", "category", "duration_minutes",
                       "buffer_minutes", "price_cents",
                       "requires_chair_type", "chemical", "chemical_type",
                       "required_specialty", "deposit_percent", "notes",
                       "active")

    def update_service(self, service_id, **fields):
        self._reject_unknown(fields, self._SERVICE_FIELDS)
        self._get_or_404("services", service_id, "service")
        values = {}
        for key, value in fields.items():
            if key == "name":
                values[key] = require_text(value, key, 200)
            elif key == "category":
                if value not in SERVICE_CATEGORIES:
                    raise ValidationError(
                        f"category must be one of {SERVICE_CATEGORIES}")
                values[key] = value
            elif key == "duration_minutes":
                values[key] = require_int(value, key, 5, 12 * 60)
            elif key == "buffer_minutes":
                values[key] = require_int(value, key, 0, 240)
            elif key == "price_cents":
                values[key] = require_int(value, key, 0)
            elif key == "requires_chair_type":
                if value and value not in CHAIR_TYPES:
                    raise ValidationError(
                        f"requires_chair_type must be one of {CHAIR_TYPES}")
                values[key] = value
            elif key == "chemical":
                values[key] = self._bool_int(value, key)
            elif key == "chemical_type":
                values[key] = optional_text(value, key, 80).lower()
            elif key == "required_specialty":
                if value and value not in SPECIALTIES:
                    raise ValidationError(
                        f"required_specialty must be one of {SPECIALTIES}")
                values[key] = value
            elif key == "deposit_percent":
                values[key] = optional_int(value, key, 0, 100)
            elif key == "active":
                values[key] = self._bool_int(value, key)
            else:
                values[key] = optional_text(value, key)
        existing = self._get_or_404("services", service_id, "service")
        merged = dict(existing)
        merged.update(values)
        if merged["category"] == "color":
            if "chemical" in values and not values["chemical"]:
                raise ValidationError(
                    "color services are always chemical; change the "
                    "category first if this is not a chemical service")
            values["chemical"] = 1
            if not merged.get("chemical_type"):
                values["chemical_type"] = "chemical"
        with self.store.transaction():
            self.store.update("services", service_id, values)
        return self.store.get("services", service_id)

    def deposit_due_cents(self, service, client=None, price_cents=None):
        """Deposit rule: explicit percent wins; chemical or long
        services take the configured percent; flagged no-show clients
        take the (higher) no-show percent."""
        price = service["price_cents"] if price_cents is None else price_cents
        percent = service["deposit_percent"]
        if percent is None:
            if (service["chemical"] or service["category"] == "color"
                    or service["duration_minutes"]
                    >= self.setting_int("deposit_min_minutes")):
                percent = self.setting_int("deposit_percent_long")
            else:
                percent = 0
        if client is not None and self.client_flagged_no_show(client):
            percent = max(percent,
                          self.setting_int("no_show_deposit_percent"))
        return percent_of(price, percent)

    # -- appointments ---------------------------------------------------
    def _conflicts(self, starts, buffer_ends, barber_id, chair_id,
                   exclude_id=None):
        rows = self.store.all(
            "appointments",
            "status IN ('booked','checked_in','in_service')")
        for row in rows:
            if exclude_id and row["id"] == exclude_id:
                continue
            if row["barber_id"] != barber_id and (
                    chair_id is None or row["chair_id"] != chair_id):
                continue
            other_start = parse_datetime(row["starts_at"])
            other_end = parse_datetime(row["buffer_ends_at"] or row["ends_at"])
            if starts < other_end and other_start < buffer_ends:
                who = "barber" if row["barber_id"] == barber_id else "chair"
                raise ConflictError(
                    f"{who} already booked by appointment {row['id']} "
                    f"({row['starts_at']} to {row['buffer_ends_at']})")

    def _validate_booking(self, client, barber, chair, service, starts,
                          ends, buffer_ends, exclude_id=None,
                          allow_past=False):
        if not allow_past and starts < self.now() - timedelta(minutes=1):
            raise ValidationError("cannot book an appointment in the past")
        if not service["active"]:
            raise ValidationError("service is inactive")
        self.check_client_eligible(client, service, starts.date())
        self.check_barber_eligible(barber, service, starts, ends)
        if chair is not None:
            self.check_chair_usable(chair, service, starts)
        elif service["requires_chair_type"]:
            raise ValidationError(
                f"service requires a {service['requires_chair_type']} "
                f"station; a chair is required")
        self._conflicts(starts, buffer_ends, barber["id"],
                        chair["id"] if chair else None, exclude_id)

    def book_appointment(self, client_id, barber_id, service_id, starts_at,
                         chair_id=None, notes="", recurring_id=None):
        with self.store.transaction():
            return self._book_inner(client_id, barber_id, service_id,
                                    starts_at, chair_id, notes,
                                    recurring_id)

    def _book_inner(self, client_id, barber_id, service_id, starts_at,
                    chair_id=None, notes="", recurring_id=None):
        client = self._get_or_404("clients", client_id, "client")
        barber = self._get_or_404("barbers", barber_id, "barber")
        service = self._get_or_404("services", service_id, "service")
        chair = (self._get_or_404("chairs", chair_id, "chair")
                 if chair_id else None)
        starts = parse_datetime(starts_at, "starts_at")
        ends = starts + timedelta(minutes=service["duration_minutes"])
        buffer_ends = ends + timedelta(minutes=service["buffer_minutes"])
        self._validate_booking(client, barber, chair, service, starts,
                               ends, buffer_ends)
        row_id = self.store.insert("appointments", {
            "client_id": client_id, "barber_id": barber_id,
            "chair_id": chair_id, "service_id": service_id,
            "recurring_id": recurring_id,
            "starts_at": starts.isoformat(), "ends_at": ends.isoformat(),
            "buffer_ends_at": buffer_ends.isoformat(), "status": "booked",
            # Snapshot the quoted price: later catalog price changes
            # must not reprice an existing booking, its invoice or
            # its cancellation/no-show fee.
            "service_price_cents": service["price_cents"],
            "deposit_required_cents": self.deposit_due_cents(service,
                                                              client),
            "notes": optional_text(notes, "notes"),
            "created_at": self._stamp()})
        return self.store.get("appointments", row_id)

    def create_recurring(self, client_id, barber_id, service_id, starts_at,
                         frequency="weekly", occurrences=4, chair_id=None,
                         notes=""):
        if frequency not in ("weekly", "biweekly"):
            raise ValidationError("frequency must be weekly or biweekly")
        occurrences = require_int(occurrences, "occurrences", 2, 52)
        step = timedelta(days=7 if frequency == "weekly" else 14)
        first = parse_datetime(starts_at, "starts_at")
        with self.store.transaction():
            series_id = self.store.insert("recurring_series", {
                "client_id": client_id, "barber_id": barber_id,
                "chair_id": chair_id, "service_id": service_id,
                "frequency": frequency, "occurrences": occurrences,
                "created_at": self._stamp()})
            booked = []
            for index in range(occurrences):
                booked.append(self._book_inner(
                    client_id, barber_id, service_id,
                    (first + step * index).isoformat(), chair_id, notes,
                    recurring_id=series_id))
        return {"series_id": series_id, "appointments": booked}

    def cancel_recurring(self, series_id, from_now=True):
        series = self._get_or_404("recurring_series", series_id, "series")
        cancelled = []
        with self.store.transaction():
            self.store.update("recurring_series", series_id,
                              {"status": "cancelled"})
            for appt in self.store.all(
                    "appointments",
                    "recurring_id=? AND status='booked'", (series_id,)):
                if from_now and parse_datetime(appt["starts_at"]) < self.now():
                    continue
                cancelled.append(self._cancel_inner(
                    appt["id"], waive_fee=True))
        return {"series_id": series_id, "cancelled": cancelled}

    def add_addon(self, appointment_id, service_id):
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["status"] != "booked":
                raise ConflictError(
                    "add-ons can only be added to a booked appointment")
            addon = self._get_or_404("services", service_id, "service")
            if not addon["active"]:
                raise ValidationError("add-on service is inactive")
            client = self._get_or_404("clients", appt["client_id"],
                                      "client")
            starts = parse_datetime(appt["starts_at"])
            if starts < self.now() - timedelta(minutes=1):
                raise ConflictError(
                    "appointment start time has passed; check in or "
                    "reschedule before adding add-ons")
            self.check_client_eligible(client, addon, starts.date())
            barber = self._get_or_404("barbers", appt["barber_id"],
                                      "barber")
            # Same barber/chair eligibility as a fresh booking: an
            # inactive or unlicensed barber, or a chair with stale
            # sanitation, must not gain work via an add-on.
            self.check_barber_active_license(barber, starts.date())
            needed = addon["required_specialty"]
            if needed and needed not in csv_items(barber["specialties"]):
                raise ValidationError(
                    f"add-on requires specialty {needed!r}")
            chair = (self.store.get("chairs", appt["chair_id"])
                     if appt["chair_id"] else None)
            if chair is not None:
                self.check_chair_usable(chair, addon, starts)
            if addon["requires_chair_type"]:
                if not chair or chair["chair_type"] != addon["requires_chair_type"]:
                    raise ValidationError(
                        f"add-on requires a {addon['requires_chair_type']} "
                        f"station")
            new_ends = parse_datetime(appt["ends_at"]) + timedelta(
                minutes=addon["duration_minutes"])
            main = self._get_or_404("services", appt["service_id"],
                                    "service")
            new_buffer = new_ends + timedelta(
                minutes=max(main["buffer_minutes"],
                            addon["buffer_minutes"]))
            if not within_working_hours(self.barber_hours(barber), starts,
                                        new_ends):
                raise ConflictError(
                    "add-on pushes the appointment outside working hours")
            self._conflicts(starts, new_buffer, appt["barber_id"],
                            appt["chair_id"], exclude_id=appointment_id)
            row_id = self.store.insert("appointment_addons", {
                "appointment_id": appointment_id, "service_id": service_id,
                "price_cents": addon["price_cents"],
                "duration_minutes": addon["duration_minutes"],
                "created_at": self._stamp()})
            # The deposit must follow the new total: a flagged
            # client's 100% prepay and chemical/long percentages
            # apply to service + add-ons, never just the base price.
            # The add-on row is already inserted, so the total
            # already includes its price.
            new_total = self.appointment_total_cents(appointment_id)
            required = max(
                appt["deposit_required_cents"],
                self.deposit_due_cents(main, client,
                                       price_cents=new_total),
                appt["deposit_required_cents"]
                + self.deposit_due_cents(addon, client))
            self.store.update("appointments", appointment_id, {
                "ends_at": new_ends.isoformat(),
                "buffer_ends_at": new_buffer.isoformat(),
                "deposit_required_cents": required})
            return self.store.get("appointment_addons", row_id)

    def appointment_total_cents(self, appointment_id):
        appt = self._get_or_404("appointments", appointment_id,
                                "appointment")
        addons = self.store.all("appointment_addons",
                                "appointment_id=?", (appointment_id,))
        # Main service price is the booking-time snapshot, add-on
        # prices were already snapshotted when added.
        return (appt.get("service_price_cents") or 0) + sum(
            a["price_cents"] for a in addons)

    def effective_deposit_required_cents(self, appt, client=None):
        """Deposit required *now*: the stored requirement, raised to
        the full-prepay amount if the client has since been flagged
        for no-shows (M15: the flag must bite on existing bookings,
        not only on new ones)."""
        required = appt["deposit_required_cents"]
        if client is None:
            client = self.store.get("clients", appt["client_id"])
        if client is not None and self.client_flagged_no_show(client):
            required = max(required, percent_of(
                self.appointment_total_cents(appt["id"]),
                self.setting_int("no_show_deposit_percent")))
        return required

    def pay_deposit(self, appointment_id, amount_cents, method="card"):
        amount_cents = require_int(amount_cents, "amount_cents", 1)
        if method not in EXTERNAL_PAYMENT_METHODS or method == "gift_card":
            raise ValidationError(
                "deposit method must be cash, card or other")
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["status"] not in ACTIVE_APPOINTMENT_STATUSES:
                raise ConflictError(
                    f"cannot pay a deposit on a {appt['status']} appointment")
            required = self.effective_deposit_required_cents(appt)
            outstanding = required - appt["deposit_paid_cents"]
            if amount_cents > max(outstanding, 0):
                raise ValidationError(
                    f"deposit overpayment: only {max(outstanding, 0)} "
                    f"cents outstanding")
            self.store.insert("deposit_ledger", {
                "appointment_id": appointment_id,
                "delta_cents": amount_cents, "kind": "paid",
                "method": method, "created_at": self._stamp()})
            self.store.update("appointments", appointment_id, {
                "deposit_required_cents": required,
                "deposit_paid_cents":
                    appt["deposit_paid_cents"] + amount_cents})
        return self.store.get("appointments", appointment_id)

    def deposit_balance_cents(self, appointment_id):
        rows = self.store.all("deposit_ledger", "appointment_id=?",
                              (appointment_id,))
        return sum(row["delta_cents"] for row in rows)

    def _settle_deposit_on_fee(self, appt, fee_cents):
        """Forfeit deposit up to the fee; excess becomes client credit.
        Returns the unpaid remainder of the fee."""
        balance = self.deposit_balance_cents(appt["id"])
        forfeited = min(balance, fee_cents)
        if forfeited:
            self.store.insert("deposit_ledger", {
                "appointment_id": appt["id"], "delta_cents": -forfeited,
                "kind": "forfeited", "created_at": self._stamp()})
        excess = balance - forfeited
        if excess:
            self.store.insert("deposit_ledger", {
                "appointment_id": appt["id"], "delta_cents": -excess,
                "kind": "to_client_credit", "created_at": self._stamp()})
            self._credit_client(appt["client_id"], excess,
                                "deposit_refund", f"appointment:{appt['id']}")
        return forfeited, fee_cents - forfeited

    def _charge_fee(self, appt, fee_cents, label):
        """Invoice a cancel/no-show fee and settle the deposit
        against the invoice *total* (fee + VAT), so a deposit that
        covers the quoted fee percent is not left short by VAT.
        Excess deposit becomes client credit. Returns
        (forfeited_cents, fee_invoice_or_None)."""
        if fee_cents <= 0:
            forfeited, _unpaid = self._settle_deposit_on_fee(appt, 0)
            return forfeited, None
        invoice = self._create_invoice_inner(
            appt["client_id"],
            [{"kind": "fee", "description": label, "qty": 1,
              "unit_cents": fee_cents, "barber_id": appt["barber_id"],
              "ref_id": appt["id"]}],
            appointment_id=appt["id"], discount_percent=0)
        forfeited, _unpaid = self._settle_deposit_on_fee(
            appt, invoice["total_cents"])
        if forfeited:
            self._record_payment_inner(
                invoice["id"], forfeited, method="deposit",
                barber_id=appt["barber_id"], internal=True)
        return forfeited, self.invoice_with_balance(invoice["id"])

    def _sync_walkin_for_appointment(self, appointment_id, status):
        for walkin in self.store.all(
                "walkins", "appointment_id=?", (appointment_id,)):
            if walkin["status"] in ("waiting", "called", "in_service"):
                self.store.update("walkins", walkin["id"],
                                  {"status": status})

    def cancel_appointment(self, appointment_id, cancelled_at=None,
                           waive_fee=False):
        with self.store.transaction():
            return self._cancel_inner(appointment_id, cancelled_at,
                                      waive_fee)

    def _cancel_inner(self, appointment_id, cancelled_at=None,
                      waive_fee=False):
        appt = self._get_or_404("appointments", appointment_id,
                                "appointment")
        if appt["status"] not in ("booked", "checked_in"):
            raise ConflictError(
                f"cannot cancel a {appt['status']} appointment")
        when = (parse_datetime(cancelled_at, "cancelled_at")
                if cancelled_at else self.now())
        starts = parse_datetime(appt["starts_at"])
        # Boundary: cancelling exactly cancel_window_hours ahead is
        # on time (no fee); inside the window is late.
        late = starts - when < timedelta(
            hours=self.setting_int("cancel_window_hours"))
        total = self.appointment_total_cents(appointment_id)
        fee = 0
        if late and not waive_fee:
            fee = percent_of(total,
                             self.setting_int("late_cancel_fee_percent"))
        # A redeemed membership credit is restored: the client did
        # not receive the service (any late fee is charged in money).
        self._restore_membership_credit(appt)
        forfeited, invoice = self._charge_fee(
            appt, fee, "Late cancellation fee" if fee else "")
        self.store.update("appointments", appointment_id, {
            "status": "cancelled", "cancelled_at": when.isoformat(),
            "fee_cents": fee, "forfeited_cents": forfeited})
        self._sync_walkin_for_appointment(appointment_id, "left")
        result = self.store.get("appointments", appointment_id)
        result["fee_invoice"] = invoice
        result["late"] = late
        return result

    def mark_no_show(self, appointment_id):
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["status"] != "booked":
                raise ConflictError(
                    f"cannot mark a {appt['status']} appointment "
                    f"no-show (a checked-in client showed up; cancel "
                    f"instead if the service will not happen)")
            total = self.appointment_total_cents(appointment_id)
            fee = percent_of(total,
                             self.setting_int("no_show_fee_percent"))
            self._restore_membership_credit(appt)
            forfeited, invoice = self._charge_fee(appt, fee,
                                                  "No-show fee")
            client = self._get_or_404("clients", appt["client_id"],
                                      "client")
            self.store.update("clients", client["id"], {
                "no_show_count": client["no_show_count"] + 1})
            self.store.update("appointments", appointment_id, {
                "status": "no_show", "fee_cents": fee,
                "forfeited_cents": forfeited})
            self._sync_walkin_for_appointment(appointment_id, "left")
            result = self.store.get("appointments", appointment_id)
            result["fee_invoice"] = invoice
            result["client_no_show_count"] = client["no_show_count"] + 1
            return result

    def reschedule_appointment(self, appointment_id, new_starts_at,
                               chair_id=None):
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["status"] != "booked":
                raise ConflictError(
                    f"cannot reschedule a {appt['status']} appointment")
            client = self._get_or_404("clients", appt["client_id"],
                                      "client")
            barber = self._get_or_404("barbers", appt["barber_id"],
                                      "barber")
            service = self._get_or_404("services", appt["service_id"],
                                       "service")
            new_chair_id = chair_id if chair_id is not None else appt["chair_id"]
            chair = (self._get_or_404("chairs", new_chair_id, "chair")
                     if new_chair_id else None)
            starts = parse_datetime(new_starts_at, "new_starts_at")
            duration = (parse_datetime(appt["ends_at"])
                        - parse_datetime(appt["starts_at"]))
            buffer = (parse_datetime(appt["buffer_ends_at"])
                      - parse_datetime(appt["ends_at"]))
            ends = starts + duration
            self._validate_booking(client, barber, chair, service, starts,
                                   ends, ends + buffer,
                                   exclude_id=appointment_id)
            redeemed = self._active_redemption(appt["id"])
            if redeemed:
                membership = self.store.get("memberships",
                                            redeemed["membership_id"])
                expires = parse_date(membership["expires_on"], "expires")
                if expires and starts.date() > expires:
                    raise ConflictError(
                        "redeemed membership expires before the new "
                        "appointment date; cancel (credit is restored) "
                        "and rebook instead")
            self.store.update("appointments", appointment_id, {
                "starts_at": starts.isoformat(),
                "ends_at": ends.isoformat(),
                "buffer_ends_at": (ends + buffer).isoformat(),
                "chair_id": new_chair_id})
        return self.store.get("appointments", appointment_id)

    def _revalidate_for_service(self, appt, include_client=True):
        """Re-check eligibility at check-in/start: things may have
        changed since booking (barber deactivated, license lapsed,
        client deactivated, service made chemical/inactive, chair
        sanitation stale *now*)."""
        starts = parse_datetime(appt["starts_at"])
        on = max(self.today(), starts.date())
        barber = self._get_or_404("barbers", appt["barber_id"], "barber")
        self.check_barber_active_license(barber, on)
        service = self._get_or_404("services", appt["service_id"],
                                   "service")
        if not service["active"]:
            raise ValidationError("service is inactive")
        if include_client:
            client = self._get_or_404("clients", appt["client_id"],
                                      "client")
            self.check_client_eligible(client, service, on)
        if appt["chair_id"]:
            chair = self._get_or_404("chairs", appt["chair_id"], "chair")
            self.check_chair_usable(chair, service, starts,
                                    for_booking=False)
        return barber, service

    def check_in(self, appointment_id):
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["status"] != "booked":
                raise ConflictError(
                    f"cannot check in a {appt['status']} appointment")
            self._revalidate_for_service(appt)
            # Persist a raised deposit requirement (no-show flag
            # acquired after booking) so it can be paid before start.
            required = self.effective_deposit_required_cents(appt)
            self.store.update("appointments", appointment_id, {
                "status": "checked_in",
                "deposit_required_cents": required,
                "checked_in_at": self._stamp()})
        return self.store.get("appointments", appointment_id)

    def start_service(self, appointment_id):
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["status"] != "checked_in":
                raise ConflictError(
                    "appointment must be checked in before starting "
                    f"(status: {appt['status']})")
            self._revalidate_for_service(appt)
            required = self.effective_deposit_required_cents(appt)
            if appt["deposit_paid_cents"] < required:
                raise ConflictError(
                    f"required deposit is not fully paid yet "
                    f"({appt['deposit_paid_cents']} of {required} "
                    f"cents paid)")
            self.store.update("appointments", appointment_id, {
                "status": "in_service", "started_at": self._stamp()})
        return self.store.get("appointments", appointment_id)

    def complete_appointment(self, appointment_id, discount_percent=0,
                             membership_id=None):
        """Complete and invoice service + add-ons; apply paid deposit.

        A membership redemption covers the main service line (recorded
        as a 100% line credit via a negative membership line) so the
        invoice still shows the value delivered.
        """
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            # Lifecycle is booked -> checked_in -> in_service ->
            # completed. Completing straight from checked_in would
            # bypass the deposit gate in start_service, so it is
            # rejected; the deposit gate is also repeated here.
            if appt["status"] != "in_service":
                raise ConflictError(
                    f"cannot complete a {appt['status']} appointment; "
                    f"check in and start the service first")
            # No license/client/sanitation re-check here: start_service
            # already gated the work, and blocking completion would
            # only trap the invoice for work already performed. The
            # deposit gate is repeated (pay_deposit still works while
            # in_service, so this cannot wedge the appointment).
            required = self.effective_deposit_required_cents(appt)
            if appt["deposit_paid_cents"] < required:
                raise ConflictError(
                    f"required deposit is not fully paid yet "
                    f"({appt['deposit_paid_cents']} of {required} "
                    f"cents paid)")
            service = self._get_or_404("services", appt["service_id"],
                                       "service")
            price = appt.get("service_price_cents") or 0
            lines = [{"kind": "service", "description": service["name"],
                      "qty": 1, "unit_cents": price,
                      "barber_id": appt["barber_id"],
                      "ref_id": service["id"]}]
            for addon in self.store.all("appointment_addons",
                                        "appointment_id=?",
                                        (appointment_id,)):
                addon_service = self.store.get("services",
                                               addon["service_id"])
                lines.append({
                    "kind": "addon",
                    "description": addon_service["name"] if addon_service
                    else "Add-on",
                    "qty": 1, "unit_cents": addon["price_cents"],
                    "barber_id": appt["barber_id"],
                    "ref_id": addon["service_id"]})
            # Exactly one credit per appointment: if it was already
            # redeemed (redeem-then-complete is the natural flow),
            # do not debit again and do not re-validate expiry --
            # the credit was legitimately taken for this service.
            redeemed = self._active_redemption(appointment_id)
            if redeemed:
                use_membership = redeemed["membership_id"]
                if membership_id and membership_id != use_membership:
                    raise ConflictError(
                        "appointment already redeemed a different "
                        "membership")
            else:
                use_membership = membership_id or appt["membership_id"]
                if use_membership:
                    self._redeem_membership_inner(use_membership, appt)
            if use_membership:
                lines.append({
                    "kind": "membership_credit",
                    "description": "Membership credit",
                    "qty": 1, "unit_cents": -price,
                    "barber_id": appt["barber_id"],
                    "ref_id": use_membership})
            invoice = self._create_invoice_inner(
                appt["client_id"], lines, appointment_id=appointment_id,
                discount_percent=discount_percent, internal=True)
            balance = self.deposit_balance_cents(appointment_id)
            applied = min(balance, invoice["total_cents"])
            if applied:
                self.store.insert("deposit_ledger", {
                    "appointment_id": appointment_id,
                    "delta_cents": -applied, "kind": "applied",
                    "created_at": self._stamp()})
                self._record_payment_inner(
                    invoice["id"], applied, method="deposit",
                    barber_id=appt["barber_id"], internal=True)
            excess = balance - applied
            if excess:
                self.store.insert("deposit_ledger", {
                    "appointment_id": appointment_id,
                    "delta_cents": -excess, "kind": "to_client_credit",
                    "created_at": self._stamp()})
                self._credit_client(appt["client_id"], excess,
                                    "deposit_refund",
                                    f"appointment:{appointment_id}")
            self.store.update("appointments", appointment_id, {
                "status": "completed", "completed_at": self._stamp(),
                "membership_id": use_membership})
            self._sync_walkin_for_appointment(appointment_id, "done")
            result = self.store.get("appointments", appointment_id)
            result["invoice"] = self.invoice_with_balance(invoice["id"])
            return result

    # -- walk-ins ---------------------------------------------------------
    def add_walkin(self, service_id, client_id=None, client_name="",
                   barber_id=None, notes=""):
        service = self._get_or_404("services", service_id, "service")
        if not service["active"]:
            raise ValidationError("service is inactive")
        if client_id:
            client = self._get_or_404("clients", client_id, "client")
            if not client["active"]:
                raise ValidationError("client is inactive")
            client_name = client_name or client["name"]
        name = require_text(client_name, "client_name", 200)
        if barber_id:
            barber = self._get_or_404("barbers", barber_id, "barber")
            if not barber["active"]:
                raise ValidationError("barber is inactive")
        with self.store.transaction():
            row_id = self.store.insert("walkins", {
                "client_id": client_id, "client_name": name,
                "service_id": service_id, "barber_id": barber_id,
                "arrived_at": self._stamp(), "status": "waiting",
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
        result = self.store.get("walkins", row_id)
        result["estimated_wait_minutes"] = self.walkin_wait_minutes(row_id)
        return result

    def walkin_wait_minutes(self, walkin_id):
        """Estimate: work queued ahead for the same barber (or any
        barber when unassigned, divided across active barbers), plus
        remaining time of in-service appointments."""
        walkin = self._get_or_404("walkins", walkin_id, "walkin")
        if walkin["status"] != "waiting":
            return 0
        now = self.now()
        busy = 0
        for appt in self.store.all(
                "appointments", "status IN ('checked_in','in_service')"):
            if walkin["barber_id"] and appt["barber_id"] != walkin["barber_id"]:
                continue
            remaining = (parse_datetime(appt["buffer_ends_at"])
                         - now).total_seconds() / 60
            busy += max(0, int(remaining))
        ahead = 0
        # "called" walk-ins ahead are still ahead: being called to
        # the chair does not make the queue behind them vanish.
        for other in self.store.all(
                "walkins", "status IN ('waiting','called')",
                order="arrived_at, id"):
            if other["id"] == walkin_id:
                break
            if (walkin["barber_id"] and other["barber_id"]
                    and other["barber_id"] != walkin["barber_id"]):
                continue
            service = self.store.get("services", other["service_id"])
            if service:
                ahead += (service["duration_minutes"]
                          + service["buffer_minutes"])
        # Booked appointments that will start before this walk-in
        # could plausibly be served also consume the barber.
        horizon = now + timedelta(minutes=busy + ahead)
        for appt in self.store.all("appointments", "status='booked'",
                                   order="starts_at"):
            starts = parse_datetime(appt["starts_at"])
            if starts < now - timedelta(minutes=15):
                continue
            if walkin["barber_id"] and \
                    appt["barber_id"] != walkin["barber_id"]:
                continue
            if starts <= horizon:
                minutes = int((parse_datetime(appt["buffer_ends_at"])
                               - starts).total_seconds() // 60)
                ahead += max(0, minutes)
                horizon = now + timedelta(minutes=busy + ahead)
        if not walkin["barber_id"]:
            barbers = max(1, len([b for b in self.store.all("barbers")
                                  if b["active"]]))
            return (busy + ahead + barbers - 1) // barbers
        return busy + ahead

    def walkin_queue(self):
        queue = []
        for walkin in self.store.all("walkins", "status='waiting'",
                                     order="arrived_at, id"):
            entry = dict(walkin)
            entry["estimated_wait_minutes"] = self.walkin_wait_minutes(
                walkin["id"])
            queue.append(entry)
        return queue

    def call_walkin(self, walkin_id):
        with self.store.transaction():
            walkin = self._get_or_404("walkins", walkin_id, "walkin")
            if walkin["status"] != "waiting":
                raise ConflictError(
                    f"cannot call a {walkin['status']} walk-in")
            self.store.update("walkins", walkin_id, {"status": "called"})
        return self.store.get("walkins", walkin_id)

    def leave_walkin(self, walkin_id):
        with self.store.transaction():
            walkin = self._get_or_404("walkins", walkin_id, "walkin")
            if walkin["status"] not in ("waiting", "called"):
                raise ConflictError(
                    f"cannot mark a {walkin['status']} walk-in as left")
            self.store.update("walkins", walkin_id, {"status": "left"})
        return self.store.get("walkins", walkin_id)

    def seat_walkin(self, walkin_id, barber_id, chair_id=None):
        """Turn a walk-in into an appointment starting now, checked in."""
        with self.store.transaction():
            walkin = self._get_or_404("walkins", walkin_id, "walkin")
            if walkin["status"] not in ("waiting", "called"):
                raise ConflictError(
                    f"cannot seat a {walkin['status']} walk-in")
            client_id = walkin["client_id"]
            if not client_id:
                client_id = self.store.insert("clients", {
                    "name": walkin["client_name"],
                    "created_at": self._stamp()})
            appt = self._book_inner(client_id, barber_id,
                                    walkin["service_id"],
                                    self.now().isoformat(), chair_id,
                                    notes="Walk-in")
            self.store.update("appointments", appt["id"], {
                "status": "checked_in", "checked_in_at": self._stamp()})
            self.store.update("walkins", walkin_id, {
                "status": "in_service", "appointment_id": appt["id"],
                "client_id": client_id})
            result = self.store.get("walkins", walkin_id)
            result["appointment"] = self.store.get("appointments",
                                                   appt["id"])
            return result

    def finish_walkin(self, walkin_id):
        """Finish a seated walk-in by completing its appointment
        (starting it first if needed, so the deposit gate applies),
        which invoices the service and frees barber and chair.
        Returns the walk-in with its appointment and invoice."""
        with self.store.transaction():
            walkin = self._get_or_404("walkins", walkin_id, "walkin")
            if walkin["status"] != "in_service":
                raise ConflictError(
                    f"cannot finish a {walkin['status']} walk-in")
            result = None
            if walkin["appointment_id"]:
                appt = self.store.get("appointments",
                                      walkin["appointment_id"])
                if appt and appt["status"] == "checked_in":
                    self.start_service(appt["id"])
                    appt = self.store.get("appointments", appt["id"])
                if appt and appt["status"] == "in_service":
                    result = self.complete_appointment(appt["id"])
            self.store.update("walkins", walkin_id, {"status": "done"})
            finished = self.store.get("walkins", walkin_id)
            if result is not None:
                finished["appointment"] = result
                finished["invoice"] = result["invoice"]
            elif walkin["appointment_id"]:
                finished["appointment"] = self.store.get(
                    "appointments", walkin["appointment_id"])
            return finished

    # -- memberships ------------------------------------------------------
    def add_membership_plan(self, name, plan_type="pack", price_cents=0,
                            credits=0, fair_use_cap=0, valid_days=365,
                            category="", notes=""):
        if plan_type not in PLAN_TYPES:
            raise ValidationError(f"plan_type must be one of {PLAN_TYPES}")
        if category and category not in SERVICE_CATEGORIES:
            raise ValidationError(
                f"category must be one of {SERVICE_CATEGORIES}")
        credits = require_int(credits, "credits", 0, 10000)
        fair_use_cap = require_int(fair_use_cap, "fair_use_cap", 0, 10000)
        if plan_type in ("pack", "family") and credits < 1:
            raise ValidationError("pack/family plans need credits >= 1")
        if plan_type == "monthly" and fair_use_cap < 1:
            raise ValidationError(
                "monthly plans need a fair-use cap >= 1 per month")
        with self.store.transaction():
            row_id = self.store.insert("membership_plans", {
                "name": require_text(name, "name", 200),
                "plan_type": plan_type,
                "price_cents": require_int(price_cents, "price_cents", 0),
                "credits": credits, "fair_use_cap": fair_use_cap,
                "valid_days": require_int(valid_days, "valid_days", 1, 3650),
                "category": category,
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self.store.get("membership_plans", row_id)

    def sell_membership(self, client_id, plan_id, starts_on=None,
                        family_client_ids=None, method="card",
                        record_payment=True):
        client = self._get_or_404("clients", client_id, "client")
        if not client["active"]:
            raise ValidationError("client is inactive")
        plan = self._get_or_404("membership_plans", plan_id, "plan")
        if not plan["active"]:
            raise ValidationError("membership plan is inactive")
        # A past starts_on is allowed (migrating an existing member
        # into the system); redemption is still expiry-gated, and a
        # future starts_on cannot be redeemed before it begins.
        # expires_on = starts_on + valid_days, inclusive: the
        # membership is usable through that date.
        starts = parse_date(starts_on, "starts_on") or self.today()
        if starts + timedelta(days=plan["valid_days"]) < self.today():
            raise ValidationError(
                "membership would already be expired on that start "
                "date; refusing to take payment for it")
        family = []
        for member_id in (family_client_ids or []):
            self._get_or_404("clients", member_id, "client")
            if member_id != client_id and member_id not in family:
                family.append(member_id)
        if family and plan["plan_type"] != "family":
            raise ValidationError(
                "family members can only join a family plan")
        with self.store.transaction():
            membership_id = self.store.insert("memberships", {
                "client_id": client_id, "plan_id": plan_id,
                "starts_on": starts.isoformat(),
                "expires_on": (starts + timedelta(
                    days=plan["valid_days"])).isoformat(),
                "status": "active",
                "credits_remaining": plan["credits"],
                "used_in_period": 0,
                "period_starts_on": starts.isoformat(),
                "family_client_ids": ",".join(str(i) for i in family),
                "created_at": self._stamp()})
            self.store.insert("membership_ledger", {
                "membership_id": membership_id, "delta": plan["credits"],
                "kind": "issue", "created_at": self._stamp()})
            invoice = None
            if plan["price_cents"]:
                invoice = self._create_invoice_inner(
                    client_id,
                    [{"kind": "membership", "description": plan["name"],
                      "qty": 1, "unit_cents": plan["price_cents"],
                      "ref_id": membership_id}])
                if record_payment:
                    self._record_payment_inner(
                        invoice["id"], invoice["total_cents"],
                        method=method)
                invoice = self.invoice_with_balance(invoice["id"])
            result = self.store.get("memberships", membership_id)
            result["invoice"] = invoice
            return result

    def _membership_state(self, membership, on=None):
        """Refresh expiry / monthly period rollover (in-memory view)."""
        on = on or self.today()
        state = dict(membership)
        expires = parse_date(state["expires_on"], "expires_on")
        if state["status"] == "active" and expires and expires < on:
            state["status"] = "expired"
        plan = self.store.get("membership_plans", state["plan_id"])
        if plan and plan["plan_type"] == "monthly" \
                and state["status"] == "active":
            period_start = parse_date(state["period_starts_on"],
                                      "period") or on
            while period_start + timedelta(days=30) <= on:
                period_start += timedelta(days=30)
                state["used_in_period"] = 0
            state["period_starts_on"] = period_start.isoformat()
        return state

    def get_membership(self, membership_id):
        membership = self._get_or_404("memberships", membership_id,
                                      "membership")
        state = self._membership_state(membership)
        if state["status"] != membership["status"] or \
                state["used_in_period"] != membership["used_in_period"]:
            with self.store.transaction():
                self.store.update("memberships", membership_id, {
                    "status": state["status"],
                    "used_in_period": state["used_in_period"],
                    "period_starts_on": state["period_starts_on"]})
        return self.store.get("memberships", membership_id)

    def freeze_membership(self, membership_id):
        with self.store.transaction():
            membership = self.get_membership(membership_id)
            if membership["status"] != "active":
                raise ConflictError(
                    f"cannot freeze a {membership['status']} membership")
            self.store.update("memberships", membership_id, {
                "status": "frozen", "frozen_on": self.today().isoformat()})
        return self.store.get("memberships", membership_id)

    def unfreeze_membership(self, membership_id):
        with self.store.transaction():
            membership = self._get_or_404("memberships", membership_id,
                                          "membership")
            if membership["status"] != "frozen":
                raise ConflictError("membership is not frozen")
            frozen_on = parse_date(membership["frozen_on"], "frozen_on")
            frozen_days = max(0, (self.today() - frozen_on).days) \
                if frozen_on else 0
            expires = parse_date(membership["expires_on"], "expires_on")
            new_expires = expires + timedelta(days=frozen_days)
            values = {"status": "active", "frozen_on": "",
                      "expires_on": new_expires.isoformat()}
            period_start = parse_date(membership["period_starts_on"],
                                      "period_starts_on")
            if period_start:
                # Freeze pauses the fair-use clock as well as expiry:
                # the current period resumes where it left off.
                values["period_starts_on"] = (
                    period_start + timedelta(days=frozen_days)).isoformat()
            self.store.update("memberships", membership_id, values)
            result = self.store.get("memberships", membership_id)
            result["frozen_days_credited"] = frozen_days
            return result

    def cancel_membership(self, membership_id):
        with self.store.transaction():
            membership = self._get_or_404("memberships", membership_id,
                                          "membership")
            if membership["status"] == "cancelled":
                raise ConflictError("membership is already cancelled")
            self.store.update("memberships", membership_id,
                              {"status": "cancelled"})
        return self.store.get("memberships", membership_id)

    def _active_redemption(self, appointment_id):
        """The ledger redeem row currently in force for an
        appointment, or None (a later restore cancels it)."""
        active = None
        for row in self.store.all(
                "membership_ledger", "appointment_id=?",
                (appointment_id,), order="id"):
            if row["kind"] == "redeem":
                active = row
            elif row["kind"] == "restore":
                active = None
        return active

    def _restore_membership_credit(self, appt):
        """Give back a credit redeemed for this appointment (cancel /
        no-show / void). Idempotent: a second call is a no-op."""
        redeemed = self._active_redemption(appt["id"])
        if not redeemed:
            return None
        membership = self.store.get("memberships",
                                    redeemed["membership_id"])
        if membership is None:
            return None
        plan = self.store.get("membership_plans", membership["plan_id"])
        if plan and plan["plan_type"] == "monthly":
            # Only decrement if the redemption fell in the current
            # fair-use period; a rolled-over period starts fresh.
            period_start = parse_date(membership["period_starts_on"],
                                      "period_starts_on")
            redeemed_on = parse_datetime(
                redeemed["created_at"]).date() \
                if redeemed["created_at"] else None
            if period_start and redeemed_on and \
                    redeemed_on >= period_start and \
                    membership["used_in_period"] > 0:
                self.store.update("memberships", membership["id"], {
                    "used_in_period": membership["used_in_period"] - 1})
            delta = 0
        else:
            self.store.update("memberships", membership["id"], {
                "credits_remaining":
                    membership["credits_remaining"] + 1})
            delta = 1
        self.store.insert("membership_ledger", {
            "membership_id": membership["id"],
            "appointment_id": appt["id"], "delta": delta,
            "kind": "restore", "created_at": self._stamp()})
        return membership["id"]

    def _redeem_membership_inner(self, membership_id, appt):
        if self._active_redemption(appt["id"]):
            raise ConflictError(
                "appointment already redeemed a membership credit")
        membership = self.get_membership(membership_id)
        plan = self._get_or_404("membership_plans", membership["plan_id"],
                                "plan")
        service = self._get_or_404("services", appt["service_id"],
                                   "service")
        try:
            members = {membership["client_id"]} | {
                int(i) for i in csv_items(membership["family_client_ids"])}
        except ValueError:
            raise ValidationError(
                "membership family_client_ids data is corrupt") from None
        if appt["client_id"] not in members:
            raise ValidationError(
                "appointment client is not a member of this membership")
        # Validity is judged on the appointment date, not today:
        # pre-redeeming for a date after expiry (or before the
        # membership starts) is rejected up front instead of
        # wedging the appointment at completion time. Conversely a
        # service performed before expiry may still be redeemed at
        # completion after the expiry date.
        appt_date = parse_datetime(appt["starts_at"]).date()
        starts_on = parse_date(membership["starts_on"], "starts_on")
        expires_on = parse_date(membership["expires_on"], "expires_on")
        status = membership["status"]
        if status == "expired" and expires_on and appt_date <= expires_on:
            status = "active"
        if status != "active":
            raise ConflictError(
                f"membership is {membership['status']}; cannot redeem")
        if starts_on and appt_date < starts_on:
            raise ConflictError(
                "membership has not started yet on the appointment date")
        if expires_on and appt_date > expires_on:
            raise ConflictError(
                "membership expires before the appointment date")
        if plan["category"] and service["category"] != plan["category"]:
            raise ValidationError(
                f"plan covers {plan['category']} services only")
        if plan["plan_type"] == "monthly":
            if membership["used_in_period"] >= plan["fair_use_cap"]:
                raise ConflictError(
                    "monthly fair-use cap reached for this period")
            self.store.update("memberships", membership_id, {
                "used_in_period": membership["used_in_period"] + 1,
                "period_starts_on": membership["period_starts_on"]})
            delta = 0
        else:
            if membership["credits_remaining"] < 1:
                raise ConflictError("no membership credits remaining")
            self.store.update("memberships", membership_id, {
                "credits_remaining": membership["credits_remaining"] - 1})
            delta = -1
        self.store.insert("membership_ledger", {
            "membership_id": membership_id,
            "appointment_id": appt["id"], "delta": delta, "kind": "redeem",
            "created_at": self._stamp()})
        return self.store.get("memberships", membership_id)

    def redeem_membership(self, membership_id, appointment_id):
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["status"] not in ACTIVE_APPOINTMENT_STATUSES:
                raise ConflictError(
                    f"cannot redeem on a {appt['status']} appointment")
            result = self._redeem_membership_inner(membership_id, appt)
            self.store.update("appointments", appointment_id,
                              {"membership_id": membership_id})
            return result

    def add_membership_credits(self, membership_id, credits, notes=""):
        credits = require_int(credits, "credits", 1, 10000)
        with self.store.transaction():
            membership = self.get_membership(membership_id)
            if membership["status"] in ("cancelled", "expired"):
                raise ConflictError(
                    f"cannot top up a {membership['status']} membership")
            self.store.update("memberships", membership_id, {
                "credits_remaining":
                    membership["credits_remaining"] + credits})
            self.store.insert("membership_ledger", {
                "membership_id": membership_id, "delta": credits,
                "kind": "top_up", "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self.store.get("memberships", membership_id)

    # -- client credit ------------------------------------------------------
    def _credit_client(self, client_id, delta_cents, kind, ref=""):
        self.store.insert("client_credit_ledger", {
            "client_id": client_id, "delta_cents": delta_cents,
            "kind": kind, "ref": ref, "created_at": self._stamp()})

    def client_balance_cents(self, client_id):
        self._get_or_404("clients", client_id, "client")
        rows = self.store.all("client_credit_ledger", "client_id=?",
                              (client_id,))
        return sum(row["delta_cents"] for row in rows)

    def add_client_credit(self, client_id, amount_cents, notes=""):
        amount_cents = require_int(amount_cents, "amount_cents", 1)
        self._get_or_404("clients", client_id, "client")
        with self.store.transaction():
            self._credit_client(client_id, amount_cents, "top_up",
                                optional_text(notes, "notes", 200))
        return {"client_id": client_id,
                "balance_cents": self.client_balance_cents(client_id)}

    # -- retail inventory -----------------------------------------------------
    def add_product(self, sku, name, category="other", price_cents=0,
                    cost_cents=0, stock_qty=0, reorder_point=0, notes=""):
        if category not in PRODUCT_CATEGORIES:
            raise ValidationError(
                f"category must be one of {PRODUCT_CATEGORIES}")
        stock_qty = require_int(stock_qty, "stock_qty", 0)
        with self.store.transaction():
            row_id = self.store.insert("products", {
                "sku": require_text(sku, "sku", 80),
                "name": require_text(name, "name", 200),
                "category": category,
                "price_cents": require_int(price_cents, "price_cents", 0),
                "cost_cents": require_int(cost_cents, "cost_cents", 0),
                "stock_qty": stock_qty,
                "reorder_point": require_int(reorder_point,
                                             "reorder_point", 0),
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
            if stock_qty:
                self.store.insert("stock_movements", {
                    "product_id": row_id, "delta": stock_qty,
                    "reason": "opening", "created_at": self._stamp()})
        return self.store.get("products", row_id)

    _PRODUCT_FIELDS = ("name", "category", "price_cents", "cost_cents",
                       "reorder_point", "notes", "active")

    def update_product(self, product_id, **fields):
        self._reject_unknown(fields, self._PRODUCT_FIELDS)
        self._get_or_404("products", product_id, "product")
        values = {}
        for key, value in fields.items():
            if key == "name":
                values[key] = require_text(value, key, 200)
            elif key == "category":
                if value not in PRODUCT_CATEGORIES:
                    raise ValidationError(
                        f"category must be one of {PRODUCT_CATEGORIES}")
                values[key] = value
            elif key in ("price_cents", "cost_cents", "reorder_point"):
                values[key] = require_int(value, key, 0)
            elif key == "active":
                values[key] = self._bool_int(value, key)
            else:
                values[key] = optional_text(value, key)
        with self.store.transaction():
            self.store.update("products", product_id, values)
        return self.store.get("products", product_id)

    def _adjust_stock(self, product_id, delta, reason, ref=""):
        product = self._get_or_404("products", product_id, "product")
        new_qty = product["stock_qty"] + delta
        if new_qty < 0:
            raise ConflictError(
                f"insufficient stock for {product['sku']}: "
                f"{product['stock_qty']} on hand")
        self.store.update("products", product_id, {"stock_qty": new_qty})
        self.store.insert("stock_movements", {
            "product_id": product_id, "delta": delta, "reason": reason,
            "ref": ref, "created_at": self._stamp()})
        return new_qty

    def adjust_stock(self, product_id, delta, reason="adjustment"):
        delta = require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta cannot be zero")
        if reason not in ("purchase", "adjustment", "waste", "return",
                          "opening"):
            raise ValidationError(f"unknown stock reason {reason!r}")
        with self.store.transaction():
            self._adjust_stock(product_id, delta, reason)
        return self.store.get("products", product_id)

    def low_stock(self):
        return [p for p in self.store.all("products")
                if p["active"] and p["stock_qty"] <= p["reorder_point"]]

    def sell_product(self, product_id, qty=1, client_id=None,
                     appointment_id=None, barber_id=None, method="cash",
                     discount_percent=0, gift_card_code=""):
        qty = require_int(qty, "qty", 1, 10000)
        with self.store.transaction():
            product = self._get_or_404("products", product_id, "product")
            if not product["active"]:
                raise ValidationError("product is inactive")
            if client_id:
                self._get_or_404("clients", client_id, "client")
            if appointment_id:
                appt = self._get_or_404("appointments", appointment_id,
                                        "appointment")
                client_id = client_id or appt["client_id"]
                barber_id = barber_id or appt["barber_id"]
            if barber_id:
                self._get_or_404("barbers", barber_id, "barber")
            self._adjust_stock(product_id, -qty, "sale")
            invoice = self._create_invoice_inner(
                client_id,
                [{"kind": "product", "description": product["name"],
                  "qty": qty, "unit_cents": product["price_cents"],
                  "barber_id": barber_id, "ref_id": product_id}],
                appointment_id=appointment_id,
                discount_percent=discount_percent)
            if invoice["total_cents"]:
                self._record_payment_inner(
                    invoice["id"], invoice["total_cents"], method=method,
                    barber_id=barber_id, gift_card_code=gift_card_code)
            return self.invoice_with_balance(invoice["id"])

    # -- gift cards -------------------------------------------------------------
    def create_gift_card(self, code, amount_cents, expires_on=""):
        amount_cents = require_int(amount_cents, "amount_cents", 1)
        code = require_text(code, "code", 80)
        expires = date_str(expires_on, "expires_on")
        if expires and parse_date(expires, "expires_on") < self.today():
            raise ValidationError(
                "gift card expiry is in the past; it could never be spent")
        with self.store.transaction():
            row_id = self.store.insert("gift_cards", {
                "code": code, "initial_cents": amount_cents,
                "balance_cents": amount_cents, "expires_on": expires,
                "created_at": self._stamp()})
            self.store.insert("gift_card_ledger", {
                "gift_card_id": row_id, "delta_cents": amount_cents,
                "kind": "issue", "created_at": self._stamp()})
        return self.store.get("gift_cards", row_id)

    def gift_card_by_code(self, code):
        card = self.store.find("gift_cards", "code",
                               require_text(code, "code", 80))
        if card is None:
            raise NotFoundError("gift card not found")
        return card

    def _debit_gift_card(self, code, amount_cents, ref=""):
        card = self.gift_card_by_code(code)
        if not card["active"]:
            raise ValidationError("gift card is inactive")
        expires = parse_date(card["expires_on"], "expires_on")
        if expires and expires < self.today():
            raise ValidationError("gift card has expired")
        if amount_cents > card["balance_cents"]:
            raise ValidationError(
                f"gift card balance is {card['balance_cents']} cents")
        self.store.update("gift_cards", card["id"], {
            "balance_cents": card["balance_cents"] - amount_cents})
        self.store.insert("gift_card_ledger", {
            "gift_card_id": card["id"], "delta_cents": -amount_cents,
            "kind": "redeem", "ref": ref, "created_at": self._stamp()})
        return card

    def _credit_gift_card(self, code, amount_cents, ref=""):
        card = self.gift_card_by_code(code)
        self.store.update("gift_cards", card["id"], {
            "balance_cents": card["balance_cents"] + amount_cents})
        self.store.insert("gift_card_ledger", {
            "gift_card_id": card["id"], "delta_cents": amount_cents,
            "kind": "refund", "ref": ref, "created_at": self._stamp()})
        return card

    # -- invoices & payments -------------------------------------------------------
    def create_invoice(self, client_id, lines, appointment_id=None,
                       discount_percent=0, notes=""):
        with self.store.transaction():
            return self.invoice_with_balance(self._create_invoice_inner(
                client_id, lines, appointment_id, discount_percent,
                notes)["id"])

    def _create_invoice_inner(self, client_id, lines, appointment_id=None,
                              discount_percent=0, notes="",
                              internal=False):
        if client_id:
            self._get_or_404("clients", client_id, "client")
        if appointment_id:
            self._get_or_404("appointments", appointment_id, "appointment")
        if not isinstance(lines, list) or not lines:
            raise ValidationError("invoice needs at least one line")
        discount_percent = require_int(discount_percent,
                                       "discount_percent", 0, 100)
        cap = self.setting_int("max_discount_percent")
        if discount_percent > cap:
            raise ValidationError(
                f"discount {discount_percent}% exceeds the shop cap "
                f"of {cap}%")
        cleaned = []
        subtotal = 0
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError("invoice lines must be objects")
            qty = require_int(line.get("qty", 1), "qty", 1, 10000)
            unit = require_int(line.get("unit_cents", 0), "unit_cents")
            kind = line.get("kind", "service")
            if kind not in ("service", "addon", "product", "fee",
                            "membership", "membership_credit", "other"):
                raise ValidationError(f"unknown line kind {kind!r}")
            if kind == "membership_credit" and not internal:
                # Only the completion path may create membership
                # credit lines; a public negative line would be an
                # uncapped discount with no membership behind it.
                raise ValidationError(
                    "membership_credit lines are created only by "
                    "completing an appointment with a membership")
            if unit < 0 and kind != "membership_credit":
                raise ValidationError(
                    "negative lines are only allowed for membership credit")
            barber_id = optional_int(line.get("barber_id"), "barber_id", 1)
            if barber_id:
                self._get_or_404("barbers", barber_id, "barber")
            cleaned.append({
                "kind": kind,
                "description": optional_text(
                    line.get("description", ""), "description", 300),
                "qty": qty, "unit_cents": unit,
                "line_cents": qty * unit, "barber_id": barber_id,
                "ref_id": optional_int(line.get("ref_id"), "ref_id", 1)})
            subtotal += qty * unit
        if subtotal < 0:
            raise ValidationError("invoice subtotal cannot be negative")
        discount = percent_of(subtotal, discount_percent)
        net = subtotal - discount
        vat_bps = self.setting_int("vat_bps")
        vat = bps_of(net, vat_bps)
        total = net + vat
        issued = self.today()
        invoice_id = self.store.insert("invoices", {
            "client_id": client_id, "appointment_id": appointment_id,
            "status": "open" if total else "paid",
            "subtotal_cents": subtotal,
            "discount_percent": discount_percent,
            "discount_cents": discount, "vat_bps": vat_bps,
            "vat_cents": vat, "total_cents": total,
            "issued_on": issued.isoformat(),
            "due_on": (issued + timedelta(
                days=self.setting_int("invoice_due_days"))).isoformat(),
            "notes": optional_text(notes, "notes"),
            "created_at": self._stamp()})
        for line in cleaned:
            line["invoice_id"] = invoice_id
            self.store.insert("invoice_lines", line)
        return self.store.get("invoices", invoice_id)

    def invoice_paid_cents(self, invoice_id):
        rows = self.store.all("payments", "invoice_id=?", (invoice_id,))
        return sum(r["amount_cents"] - r["refunded_cents"] for r in rows)

    def invoice_with_balance(self, invoice_id):
        invoice = self._get_or_404("invoices", invoice_id, "invoice")
        paid = self.invoice_paid_cents(invoice_id)
        invoice["paid_cents"] = paid
        invoice["balance_cents"] = invoice["total_cents"] - paid
        invoice["lines"] = self.store.all("invoice_lines",
                                          "invoice_id=?", (invoice_id,))
        invoice["payments"] = self.store.all("payments",
                                             "invoice_id=?", (invoice_id,))
        return invoice

    def record_payment(self, invoice_id, amount_cents, method="cash",
                       tip_cents=0, barber_id=None, gift_card_code="",
                       notes=""):
        with self.store.transaction():
            return self._record_payment_inner(
                invoice_id, amount_cents, method, tip_cents, barber_id,
                gift_card_code, notes)

    def _record_payment_inner(self, invoice_id, amount_cents, method="cash",
                              tip_cents=0, barber_id=None,
                              gift_card_code="", notes="",
                              internal=False):
        amount_cents = require_int(amount_cents, "amount_cents", 0)
        tip_cents = require_int(tip_cents, "tip_cents", 0)
        if amount_cents == 0 and tip_cents == 0:
            raise ValidationError("payment amount and tip cannot both be 0")
        allowed = EXTERNAL_PAYMENT_METHODS + ("client_credit",)
        if internal:
            allowed = allowed + ("deposit",)
        if method not in allowed:
            raise ValidationError(f"method must be one of {allowed}")
        invoice = self._get_or_404("invoices", invoice_id, "invoice")
        if invoice["status"] == "void":
            raise ConflictError("cannot pay a void invoice")
        balance = invoice["total_cents"] - self.invoice_paid_cents(invoice_id)
        if amount_cents > balance:
            raise ValidationError(
                f"overpayment: invoice balance is {balance} cents")
        if barber_id is None and invoice["appointment_id"]:
            appt = self.store.get("appointments", invoice["appointment_id"])
            barber_id = appt["barber_id"] if appt else None
        if tip_cents and not barber_id:
            raise ValidationError("a tip needs a barber to pay it to")
        if barber_id:
            self._get_or_404("barbers", barber_id, "barber")
        # A tip paid by gift card / client credit is debited from
        # that source too (amount + tip), so payroll never owes a
        # tip the shop did not collect.
        if method == "gift_card":
            if not gift_card_code:
                raise ValidationError("gift_card_code is required")
            self._debit_gift_card(gift_card_code,
                                  amount_cents + tip_cents,
                                  f"invoice:{invoice_id}")
        if method == "client_credit":
            if not invoice["client_id"]:
                raise ValidationError(
                    "client credit needs an invoice with a client")
            if self.client_balance_cents(invoice["client_id"]) < \
                    amount_cents + tip_cents:
                raise ValidationError("insufficient client credit")
            self._credit_client(invoice["client_id"],
                                -(amount_cents + tip_cents),
                                "spend", f"invoice:{invoice_id}")
        payment_id = self.store.insert("payments", {
            "invoice_id": invoice_id, "method": method,
            "amount_cents": amount_cents, "tip_cents": tip_cents,
            "barber_id": barber_id,
            "gift_card_code": gift_card_code if method == "gift_card" else "",
            "received_at": self._stamp(),
            "notes": optional_text(notes, "notes"),
            "created_at": self._stamp()})
        if self.invoice_paid_cents(invoice_id) >= invoice["total_cents"]:
            self.store.update("invoices", invoice_id, {"status": "paid"})
        return self.store.get("payments", payment_id)

    def refund_payment(self, payment_id, amount_cents=None, tip_cents=0,
                       reason=""):
        with self.store.transaction():
            payment = self._get_or_404("payments", payment_id, "payment")
            refundable = payment["amount_cents"] - payment["refunded_cents"]
            if amount_cents is None:
                amount_cents = refundable
            amount_cents = require_int(amount_cents, "amount_cents", 0)
            tip_cents = require_int(tip_cents, "tip_cents", 0)
            if amount_cents == 0 and tip_cents == 0:
                raise ValidationError("nothing to refund")
            if amount_cents > refundable:
                raise ValidationError(
                    f"refund exceeds paid amount ({refundable} cents "
                    f"refundable)")
            tip_refundable = (payment["tip_cents"]
                              - payment["tip_refunded_cents"])
            if tip_cents > tip_refundable:
                raise ValidationError(
                    f"tip refund exceeds tip paid ({tip_refundable} cents)")
            # Refunded money returns to a spendable place, amount
            # and tip together: gift card (or client credit if the
            # card has since expired/been deactivated), client
            # credit, or -- for deposit payments -- client credit,
            # never back into a finished appointment's deposit
            # ledger where it would be stranded.
            total_refund = amount_cents + tip_cents
            invoice = self._get_or_404("invoices",
                                       payment["invoice_id"], "invoice")
            if payment["method"] == "gift_card" and total_refund:
                card = self.store.find("gift_cards", "code",
                                       payment["gift_card_code"])
                expires = parse_date(card["expires_on"], "expires_on") \
                    if card else None
                usable = bool(card and card["active"]
                              and not (expires and expires < self.today()))
                if usable:
                    self._credit_gift_card(payment["gift_card_code"],
                                           total_refund,
                                           f"payment:{payment_id}")
                elif invoice["client_id"]:
                    self._credit_client(invoice["client_id"], total_refund,
                                        "refund", f"payment:{payment_id}")
                elif card:
                    # No client to credit: reactivate/extend the card
                    # so the refunded balance is spendable again.
                    values = {"active": 1,
                              "balance_cents":
                                  card["balance_cents"] + total_refund}
                    if expires and expires < self.today():
                        values["expires_on"] = (
                            self.today() + timedelta(days=365)).isoformat()
                        values["initial_cents"] = max(
                            card["initial_cents"], values["balance_cents"])
                    self.store.update("gift_cards", card["id"], values)
                    self.store.insert("gift_card_ledger", {
                        "gift_card_id": card["id"],
                        "delta_cents": total_refund, "kind": "refund",
                        "ref": f"payment:{payment_id}",
                        "created_at": self._stamp()})
            if payment["method"] == "client_credit" and total_refund:
                if invoice["client_id"]:
                    self._credit_client(invoice["client_id"], total_refund,
                                        "refund", f"payment:{payment_id}")
            if payment["method"] == "deposit" and total_refund:
                if invoice["client_id"]:
                    self._credit_client(invoice["client_id"], total_refund,
                                        "refund", f"payment:{payment_id}")
                elif invoice["appointment_id"]:
                    self.store.insert("deposit_ledger", {
                        "appointment_id": invoice["appointment_id"],
                        "delta_cents": total_refund, "kind": "refunded",
                        "created_at": self._stamp()})
            refund_id = self.store.insert("refunds", {
                "payment_id": payment_id, "amount_cents": amount_cents,
                "tip_cents": tip_cents,
                "reason": optional_text(reason, "reason"),
                "created_at": self._stamp()})
            self.store.update("payments", payment_id, {
                "refunded_cents": payment["refunded_cents"] + amount_cents,
                "tip_refunded_cents":
                    payment["tip_refunded_cents"] + tip_cents})
            invoice = self._get_or_404("invoices", payment["invoice_id"],
                                       "invoice")
            if invoice["status"] == "paid" and \
                    self.invoice_paid_cents(invoice["id"]) < invoice["total_cents"]:
                self.store.update("invoices", invoice["id"],
                                  {"status": "open"})
            return self.store.get("refunds", refund_id)

    def void_invoice(self, invoice_id, refund_payments=False):
        with self.store.transaction():
            invoice = self._get_or_404("invoices", invoice_id, "invoice")
            if invoice["status"] == "void":
                raise ConflictError("invoice is already void")
            payments = self.store.all("payments", "invoice_id=?",
                                      (invoice_id,))
            outstanding = [p for p in payments
                           if p["amount_cents"] > p["refunded_cents"]
                           or p["tip_cents"] > p["tip_refunded_cents"]]
            if outstanding and not refund_payments:
                raise ConflictError(
                    "invoice has payments; pass refund_payments=True to "
                    "refund them and void")
            for payment in outstanding:
                self.refund_payment(
                    payment["id"],
                    payment["amount_cents"] - payment["refunded_cents"],
                    tip_cents=payment["tip_cents"]
                    - payment["tip_refunded_cents"],
                    reason="invoice void")
            for line in self.store.all("invoice_lines", "invoice_id=?",
                                       (invoice_id,)):
                if line["kind"] == "product" and line["ref_id"]:
                    product = self.store.get("products", line["ref_id"])
                    if product:
                        self._adjust_stock(line["ref_id"], line["qty"],
                                           "return",
                                           f"invoice:{invoice_id}")
                if line["kind"] == "membership":
                    # Voiding a membership sale deactivates the
                    # membership: refunded money must not leave a
                    # free, fully credited membership behind.
                    membership = self._membership_for_sale_line(
                        invoice, line)
                    if membership:
                        remaining = membership["credits_remaining"]
                        self.store.update("memberships", membership["id"], {
                            "status": "cancelled",
                            "credits_remaining": 0})
                        self.store.insert("membership_ledger", {
                            "membership_id": membership["id"],
                            "delta": -remaining, "kind": "void",
                            "notes": f"invoice:{invoice_id} voided",
                            "created_at": self._stamp()})
                if line["kind"] == "membership_credit" and \
                        invoice["appointment_id"]:
                    appt = self.store.get("appointments",
                                          invoice["appointment_id"])
                    if appt:
                        self._restore_membership_credit(appt)
            self.store.update("invoices", invoice_id, {"status": "void"})
        return self.invoice_with_balance(invoice_id)

    def _membership_for_sale_line(self, invoice, line):
        """Membership sold by an invoice line. New sales reference
        the membership id directly; legacy lines referenced the plan
        id, so fall back to the client's membership on that plan
        created closest to the invoice."""
        if line["ref_id"]:
            membership = self.store.get("memberships", line["ref_id"])
            if membership and \
                    membership["client_id"] == invoice["client_id"]:
                return membership
            candidates = [m for m in self.store.all(
                "memberships", "client_id=? AND plan_id=?",
                (invoice["client_id"], line["ref_id"]))]
            if candidates:
                return candidates[-1]
        return None

    # -- payroll ---------------------------------------------------------------
    @staticmethod
    def _allocate(numerator, denominator):
        """Integer division rounded half away from zero."""
        if denominator <= 0:
            return 0
        sign = -1 if numerator < 0 else 1
        return sign * ((abs(numerator) * 2 + denominator)
                       // (2 * denominator))

    def payroll(self, barber_id, start_on, end_on, hours=None):
        """Commission on collected money + tips + hourly base.

        See module docstring for the exact rule. ``hours`` overrides
        the scheduled-hours base calculation (e.g. actual clocked
        hours); it may be fractional and is converted to minutes.
        """
        barber = self._get_or_404("barbers", barber_id, "barber")
        start = parse_date(start_on, "start_on")
        end = parse_date(end_on, "end_on")
        if not start or not end or end < start:
            raise ValidationError("invalid payroll period")
        commissionable = 0
        collected_total = 0
        refunded_total = 0
        tips = 0
        # Tips: received in period, minus tip refunds issued in
        # period (clawback lands in the refund period).
        payments_by_id = {}
        for payment in self.store.all("payments"):
            payments_by_id[payment["id"]] = payment
            received = parse_datetime(payment["received_at"] or
                                      payment["created_at"]).date()
            if payment["barber_id"] == barber_id and \
                    start <= received <= end:
                tips += payment["tip_cents"]
        for refund in self.store.all("refunds"):
            refunded_on = parse_datetime(refund["created_at"]).date()
            payment = payments_by_id.get(refund["payment_id"])
            if payment and payment["barber_id"] == barber_id and \
                    start <= refunded_on <= end:
                tips -= refund["tip_cents"]
        for invoice in self.store.all("invoices"):
            if not invoice["total_cents"] or \
                    not invoice["subtotal_cents"]:
                continue
            # Money collected for this invoice *in this period*:
            # payments received minus refunds issued. Void invoices
            # are included so a later void/refund claws back in the
            # period it happens (same-period void nets to zero).
            collected = 0
            for payment in self.store.all("payments", "invoice_id=?",
                                          (invoice["id"],)):
                received = parse_datetime(payment["received_at"] or
                                          payment["created_at"]).date()
                if start <= received <= end:
                    collected += payment["amount_cents"]
            for refund in self.store.all("refunds"):
                payment = payments_by_id.get(refund["payment_id"])
                if not payment or payment["invoice_id"] != invoice["id"]:
                    continue
                refunded_on = parse_datetime(refund["created_at"]).date()
                if start <= refunded_on <= end:
                    collected -= refund["amount_cents"]
                    refunded_total += refund["amount_cents"]
            if not collected:
                continue
            lines = self.store.all("invoice_lines", "invoice_id=?",
                                   (invoice["id"],))
            if not any(line["barber_id"] == barber_id for line in lines):
                continue
            collected_total += collected
            net = invoice["subtotal_cents"] - invoice["discount_cents"]
            # Allocate collected money across ALL lines by share of
            # the subtotal, scaled to net-of-VAT/discount. The
            # negative membership-credit line offsets the covered
            # service, so membership-covered work earns no
            # commission and the total can never exceed collected.
            invoice_commissionable = 0
            for line in lines:
                if line["barber_id"] != barber_id:
                    continue
                if line["kind"] == "product" and not self.setting_int(
                        "commission_on_retail"):
                    continue
                if line["kind"] == "fee" and not self.setting_int(
                        "commission_on_fees"):
                    continue
                if line["kind"] == "membership":
                    continue
                numerator = (line["line_cents"] * collected * net)
                denominator = (invoice["subtotal_cents"]
                               * invoice["total_cents"])
                share = self._allocate(numerator, denominator)
                invoice_commissionable += share
            # Hard cap: never commissionable beyond the net money
            # collected for this invoice in this period (rounding
            # included), in either direction.
            net_collected = self._allocate(collected * net,
                                           invoice["total_cents"])
            if collected > 0:
                invoice_commissionable = min(invoice_commissionable,
                                             net_collected)
            else:
                invoice_commissionable = max(invoice_commissionable,
                                             net_collected)
            commissionable += invoice_commissionable
        commission = bps_of(commissionable, barber["commission_bps"])
        if hours is None:
            minutes = scheduled_minutes(self.barber_hours(barber), start,
                                        end, self.barber_days_off(barber_id))
        else:
            if isinstance(hours, bool) or not isinstance(hours, (int, float)) \
                    or hours < 0:
                raise ValidationError("hours must be a non-negative number")
            minutes = int(round(hours * 60))
        base = (barber["hourly_base_cents"] * minutes + 30) // 60
        return {
            "barber_id": barber_id, "barber_name": barber["name"],
            "start_on": start.isoformat(), "end_on": end.isoformat(),
            "scheduled_minutes": minutes,
            "base_cents": base,
            "collected_cents": collected_total,
            "refunded_cents": refunded_total,
            "commissionable_cents": commissionable,
            "commission_bps": barber["commission_bps"],
            "commission_cents": commission,
            "tips_cents": tips,
            "total_cents": base + commission + tips,
        }

    def payroll_all(self, start_on, end_on):
        return [self.payroll(barber["id"], start_on, end_on)
                for barber in self.store.all("barbers") if barber["active"]]

    # -- listings -----------------------------------------------------------------
    def list_clients(self):
        return self.store.all("clients", order="name")

    def list_barbers(self):
        return self.store.all("barbers", order="name")

    def list_chairs(self):
        chairs = []
        for chair in self.store.all("chairs", order="name"):
            entry = dict(chair)
            entry["sanitation"] = self.chair_sanitation(chair["id"])
            chairs.append(entry)
        return chairs

    def list_services(self):
        return self.store.all("services", order="category, name")

    def list_products(self):
        return self.store.all("products", order="name")

    def list_appointments(self, status=""):
        if status:
            return self.store.all("appointments", "status=?", (status,),
                                  order="starts_at")
        return self.store.all("appointments", order="starts_at")

    def list_memberships(self):
        return [self.get_membership(m["id"])
                for m in self.store.all("memberships")]

    def list_invoices(self):
        return [self.invoice_with_balance(i["id"])
                for i in self.store.all("invoices", order="id DESC")]
