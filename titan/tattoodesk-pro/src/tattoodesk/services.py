"""Business logic for TattooDesk Pro.

Every mutating method runs in one BEGIN IMMEDIATE transaction, so a
booking, deposit, completion or payment can never half-apply. For
check-then-write operations (booking, deposits, cancellation,
completion, invoices, payments, refunds, retail sales) the public
method is a thin wrapper that opens the write transaction BEFORE any
balance/status check runs, so concurrent connections (web dashboard
+ CLI on the same file) cannot race past the checks; the body lives
in the matching ``_<name>_impl`` method and its own transaction block
becomes a nested savepoint. Rules
enforced here (not just in the UI): 18+ / guardian policy, blocking
medical flags, consent validity, design approval before tattoo work,
deposit paid before work starts, artist/station/client overlap,
availability windows, expired artist certifications, overdue spore
tests blocking stations, single-use needle-lot traceability, stock
never below zero, invoice/payment/gift-card money integrity.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from .domain import (
    ARTIST_ROLES, BLOCKING_FLAGS, EXTERNAL_PAYMENT_METHODS,
    JEWELRY_MATERIALS, MEDICAL_FLAGS, PIERCING_TYPES, PRODUCT_CATEGORIES,
    SERVICE_KINDS, SETTING_INT_RANGES, SETTING_TEXT_KEYS, STATION_TYPES,
    TATTOO_STYLES, age_on, bps_of, hourly_charge,
    optional_text, overlaps, parse_date, parse_datetime, percent_of,
    require_cents, require_int, require_text, validate_availability,
    validate_choice, validate_csv_choices, validate_email,
    vat_on, within_availability)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class TattooService:
    def __init__(self, db_path="tattoodesk.db", clock=None, store=None):
        self.store = store or Store(db_path)
        self._clock = clock or datetime.now

    def now(self):
        return self._clock().replace(second=0, microsecond=0)

    def today(self):
        return self.now().date()

    def close(self):
        self.store.close()

    # ---------- settings ----------
    def get_settings(self):
        return {r["key"]: r["value"] for r in self.store.all("settings")}

    def setting_int(self, key):
        raw = self.store.get_setting(key, "0")
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise ValidationError(f"setting {key} is not an integer") from None

    def set_setting(self, key, value):
        key = require_text(key, "key", 80)
        value = str(value).strip()
        if key in SETTING_INT_RANGES:
            try:
                number = int(value)
            except ValueError:
                raise ValidationError(f"{key} must be an integer") from None
            lo, hi = SETTING_INT_RANGES[key]
            require_int(number, key, lo, hi)
            value = str(number)
        elif key not in SETTING_TEXT_KEYS:
            raise ValidationError(f"unknown setting: {key}")
        else:
            value = require_text(value, key, 120)
        with self.store.transaction():
            self.store.set_setting(key, value)
        return {key: value}

    # ---------- helpers ----------
    def _get_or_404(self, table, row_id, label):
        require_int(row_id, f"{label}_id", 1)
        row = self.store.get(table, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found")
        return row

    def _stamp(self):
        return self.now().strftime("%Y-%m-%d %H:%M")

    @staticmethod
    def _bool(value, field):
        if isinstance(value, bool):
            return 1 if value else 0
        if value in (0, 1):
            return int(value)
        raise ValidationError(f"{field} must be true or false")

    @staticmethod
    def _reject_unknown(fields, allowed):
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update: {', '.join(sorted(unknown))}")

    def _apply_update(self, table, row_id, values, unique_label=""):
        try:
            with self.store.transaction():
                self.store.update(table, row_id, values)
        except Exception as exc:
            if unique_label and "UNIQUE" in str(exc):
                raise ConflictError(
                    f"{unique_label} already exists") from None
            raise
        return self.store.get(table, row_id)

    @staticmethod
    def _date_field(value, field):
        parsed = parse_date(value, field)
        return parsed.isoformat() if parsed else ""

    # ---------- clients ----------
    def add_client(self, name, email="", phone="", date_of_birth="",
                   allergies="", medical_flags="", id_verified=False,
                   guardian_name="", guardian_consent=False,
                   consent_signed_on="", notes=""):
        dob = parse_date(date_of_birth, "date_of_birth")
        if dob and dob > self.today():
            raise ValidationError("date_of_birth is in the future")
        signed = parse_date(consent_signed_on, "consent_signed_on")
        if signed and signed > self.today():
            raise ValidationError("consent_signed_on is in the future")
        expires = ""
        if signed:
            expires = (signed + timedelta(
                days=self.setting_int("consent_valid_days"))).isoformat()
        values = dict(
            name=require_text(name, "name", 200),
            email=validate_email(email),
            phone=optional_text(phone, "phone", 40),
            date_of_birth=dob.isoformat() if dob else "",
            allergies=optional_text(allergies, "allergies", 500),
            medical_flags=validate_csv_choices(
                medical_flags, MEDICAL_FLAGS, "medical_flags"),
            id_verified=self._bool(id_verified, "id_verified"),
            guardian_name=optional_text(guardian_name, "guardian_name", 200),
            guardian_consent=self._bool(guardian_consent, "guardian_consent"),
            consent_signed_on=signed.isoformat() if signed else "",
            consent_expires_on=expires,
            notes=optional_text(notes, "notes"), active=1,
            created_at=self._stamp())
        with self.store.transaction():
            row_id = self.store.insert("clients", values)
        return self.store.get("clients", row_id)

    def update_client(self, client_id, **fields):
        client = self._get_or_404("clients", client_id, "client")
        allowed = {"name", "email", "phone", "date_of_birth", "allergies",
                   "medical_flags", "id_verified", "guardian_name",
                   "guardian_consent", "notes", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(f"cannot update: {', '.join(sorted(unknown))}")
        values = {}
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 200)
        if "date_of_birth" in fields:
            dob = parse_date(fields["date_of_birth"], "date_of_birth")
            if dob and dob > self.today():
                raise ValidationError("date_of_birth is in the future")
            values["date_of_birth"] = dob.isoformat() if dob else ""
        if "email" in fields:
            values["email"] = validate_email(fields["email"])
        if "medical_flags" in fields:
            values["medical_flags"] = validate_csv_choices(
                fields["medical_flags"], MEDICAL_FLAGS, "medical_flags")
        for key in ("phone", "allergies", "guardian_name", "notes"):
            if key in fields:
                values[key] = optional_text(fields[key], key, 2000)
        for key in ("id_verified", "guardian_consent", "active"):
            if key in fields:
                values[key] = self._bool(fields[key], key)
        with self.store.transaction():
            self.store.update("clients", client["id"], values)
        return self.store.get("clients", client["id"])

    def sign_consent(self, client_id, signed_on=None):
        client = self._get_or_404("clients", client_id, "client")
        signed = parse_date(signed_on, "signed_on") or self.today()
        if signed > self.today():
            raise ValidationError("consent cannot be signed in the future")
        expires = signed + timedelta(
            days=self.setting_int("consent_valid_days"))
        with self.store.transaction():
            self.store.update("clients", client["id"], {
                "consent_signed_on": signed.isoformat(),
                "consent_expires_on": expires.isoformat()})
        return self.store.get("clients", client["id"])

    def client_age(self, client, on=None):
        dob = parse_date(client.get("date_of_birth"), "date_of_birth")
        if dob is None:
            return None
        return age_on(dob, on or self.today())

    def consent_valid(self, client, on=None):
        on = on or self.today()
        expires = parse_date(client.get("consent_expires_on"))
        signed = parse_date(client.get("consent_signed_on"))
        return bool(signed and expires and signed <= on <= expires)

    def check_client_eligible(self, client, service, on=None):
        """Raise ValidationError if client may not receive service."""
        on = on or self.today()
        if not client["active"]:
            raise ValidationError("client is inactive")
        flags = [f for f in client["medical_flags"].split(",") if f]
        blocking = [f for f in flags if f in BLOCKING_FLAGS]
        if blocking and service["kind"] != "consultation":
            raise ValidationError(
                "blocking medical flag(s): " + ", ".join(blocking))
        if service["kind"] == "consultation":
            return
        age = self.client_age(client, on)
        if age is None:
            raise ValidationError(
                "date of birth is required for tattoo/piercing work")
        min_age = self.setting_int("min_age")
        if age < min_age:
            guardian_min_age = self.setting_int("guardian_min_age")
            if age < guardian_min_age:
                raise ValidationError(
                    f"client is {age}; guardian-consent policy never "
                    f"applies below age {guardian_min_age}")
            if not (self.setting_int("allow_minor_with_guardian")
                    and client["guardian_consent"]
                    and client["guardian_name"]):
                raise ValidationError(
                    f"client is {age}; minimum age is {min_age} "
                    "(guardian-consent policy not satisfied)")
        if not client["id_verified"]:
            raise ValidationError("ID must be verified before tattoo/piercing")
        if service["requires_consent"] and not self.consent_valid(client, on):
            raise ValidationError("signed, unexpired consent form required")

    def add_patch_test(self, client_id, substance, tested_on=None,
                       result="pending", valid_days=365, notes=""):
        client = self._get_or_404("clients", client_id, "client")
        validate_choice(result, ("pending", "negative", "positive"), "result")
        require_int(valid_days, "valid_days", 1, 3650)
        tested = parse_date(tested_on, "tested_on") or self.today()
        if tested > self.today():
            raise ValidationError("patch test cannot be in the future")
        values = dict(client_id=client["id"],
                      substance=require_text(substance, "substance", 200),
                      tested_on=tested.isoformat(), result=result,
                      expires_on=(tested + timedelta(days=valid_days)).isoformat(),
                      notes=optional_text(notes, "notes"),
                      created_at=self._stamp())
        with self.store.transaction():
            row_id = self.store.insert("patch_tests", values)
        return self.store.get("patch_tests", row_id)

    def patch_test_status(self, client_id, substance, on=None):
        on = on or self.today()
        rows = self.store.all(
            "patch_tests", "client_id=? AND substance=?",
            (client_id, substance), order="tested_on DESC, id DESC")
        if not rows:
            return "missing"
        latest = rows[0]
        if latest["result"] == "positive":
            return "positive"
        if latest["result"] == "pending":
            return "pending"
        if parse_date(latest["expires_on"]) < on:
            return "expired"
        return "negative"

    # ---------- artists / stations / services ----------
    def add_artist(self, name, role="artist", email="", phone="",
                   specialties="", piercing_types="", hourly_rate_cents=0,
                   commission_bps=0, license_expires_on="",
                   bloodborne_expires_on="", first_aid_expires_on="",
                   availability=None, portfolio_tags="", notes=""):
        validate_choice(role, ARTIST_ROLES, "role")
        dates = {}
        for field, raw in (("license_expires_on", license_expires_on),
                           ("bloodborne_expires_on", bloodborne_expires_on),
                           ("first_aid_expires_on", first_aid_expires_on)):
            parsed = parse_date(raw, field)
            dates[field] = parsed.isoformat() if parsed else ""
        values = dict(
            name=require_text(name, "name", 200), role=role,
            email=validate_email(email),
            phone=optional_text(phone, "phone", 40),
            specialties=validate_csv_choices(
                specialties, TATTOO_STYLES, "specialties"),
            piercing_types=validate_csv_choices(
                piercing_types, PIERCING_TYPES, "piercing_types"),
            hourly_rate_cents=require_cents(
                hourly_rate_cents, "hourly_rate_cents"),
            commission_bps=require_int(commission_bps, "commission_bps",
                                       0, 10000),
            availability=json.dumps(validate_availability(availability)),
            portfolio_tags=optional_text(portfolio_tags, "portfolio_tags", 500),
            notes=optional_text(notes, "notes"), active=1,
            created_at=self._stamp(), **dates)
        with self.store.transaction():
            row_id = self.store.insert("artists", values)
        return self.store.get("artists", row_id)

    def update_artist(self, artist_id, **fields):
        """Update an artist (e.g. renewed license/bloodborne dates)."""
        artist = self._get_or_404("artists", artist_id, "artist")
        allowed = {"name", "role", "email", "phone", "specialties",
                   "piercing_types", "hourly_rate_cents", "commission_bps",
                   "license_expires_on", "bloodborne_expires_on",
                   "first_aid_expires_on", "availability", "portfolio_tags",
                   "notes", "active"}
        self._reject_unknown(fields, allowed)
        values = {}
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 200)
        if "role" in fields:
            values["role"] = validate_choice(fields["role"], ARTIST_ROLES,
                                             "role")
        if "email" in fields:
            values["email"] = validate_email(fields["email"])
        if "phone" in fields:
            values["phone"] = optional_text(fields["phone"], "phone", 40)
        if "specialties" in fields:
            values["specialties"] = validate_csv_choices(
                fields["specialties"], TATTOO_STYLES, "specialties")
        if "piercing_types" in fields:
            values["piercing_types"] = validate_csv_choices(
                fields["piercing_types"], PIERCING_TYPES, "piercing_types")
        if "hourly_rate_cents" in fields:
            values["hourly_rate_cents"] = require_cents(
                fields["hourly_rate_cents"], "hourly_rate_cents")
        if "commission_bps" in fields:
            values["commission_bps"] = require_int(
                fields["commission_bps"], "commission_bps", 0, 10000)
        for field in ("license_expires_on", "bloodborne_expires_on",
                      "first_aid_expires_on"):
            if field in fields:
                values[field] = self._date_field(fields[field], field)
        if "availability" in fields:
            values["availability"] = json.dumps(
                validate_availability(fields["availability"]))
        if "portfolio_tags" in fields:
            values["portfolio_tags"] = optional_text(
                fields["portfolio_tags"], "portfolio_tags", 500)
        if "notes" in fields:
            values["notes"] = optional_text(fields["notes"], "notes")
        if "active" in fields:
            values["active"] = self._bool(fields["active"], "active")
        return self._apply_update("artists", artist["id"], values)

    def artist_certification_status(self, artist, on=None):
        on = on or self.today()
        status = {}
        for key, field in (("license", "license_expires_on"),
                           ("bloodborne", "bloodborne_expires_on"),
                           ("first_aid", "first_aid_expires_on")):
            expires = parse_date(artist.get(field))
            status[key] = ("missing" if expires is None else
                           "expired" if expires < on else "valid")
        return status

    def check_artist_eligible(self, artist, service, on=None):
        on = on or self.today()
        if not artist["active"]:
            raise ValidationError("artist is inactive")
        kind = service["kind"]
        if kind in ("tattoo_hourly", "tattoo_flat", "touchup", "coverup"):
            if artist["role"] not in ("artist", "both"):
                raise ValidationError("service requires a tattoo artist")
            if service["style"] and service["style"] not in \
                    artist["specialties"].split(","):
                raise ValidationError(
                    f"artist does not offer style {service['style']}")
        if kind == "piercing":
            if artist["role"] not in ("piercer", "both"):
                raise ValidationError("service requires a piercer")
            if service["piercing_type"] and service["piercing_type"] not in \
                    artist["piercing_types"].split(","):
                raise ValidationError(
                    f"piercer does not offer {service['piercing_type']}")
        if kind != "consultation":
            status = self.artist_certification_status(artist, on)
            bad = [k for k in ("license", "bloodborne")
                   if status[k] != "valid"]
            if bad:
                raise ValidationError(
                    "artist certification not valid: " + ", ".join(bad))

    def add_station(self, name, station_type="tattoo",
                    sterilization_required=True, autoclave_id="", notes=""):
        validate_choice(station_type, STATION_TYPES, "station_type")
        values = dict(name=require_text(name, "name", 200),
                      station_type=station_type,
                      sterilization_required=self._bool(
                          sterilization_required, "sterilization_required"),
                      autoclave_id=optional_text(autoclave_id, "autoclave_id", 100),
                      notes=optional_text(notes, "notes"), active=1,
                      created_at=self._stamp())
        try:
            with self.store.transaction():
                row_id = self.store.insert("stations", values)
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"station name already exists: {name}") from None
            raise
        return self.store.get("stations", row_id)

    def update_station(self, station_id, **fields):
        station = self._get_or_404("stations", station_id, "station")
        allowed = {"name", "station_type", "sterilization_required",
                   "autoclave_id", "notes", "active"}
        self._reject_unknown(fields, allowed)
        values = {}
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 200)
        if "station_type" in fields:
            values["station_type"] = validate_choice(
                fields["station_type"], STATION_TYPES, "station_type")
        if "sterilization_required" in fields:
            values["sterilization_required"] = self._bool(
                fields["sterilization_required"], "sterilization_required")
        if "autoclave_id" in fields:
            values["autoclave_id"] = optional_text(
                fields["autoclave_id"], "autoclave_id", 100)
        if "notes" in fields:
            values["notes"] = optional_text(fields["notes"], "notes")
        if "active" in fields:
            values["active"] = self._bool(fields["active"], "active")
        return self._apply_update("stations", station["id"], values,
                                  unique_label="station name")

    def add_service(self, name, kind, duration_minutes=60, price_cents=0,
                    hourly_rate_cents=0, min_charge_cents=0,
                    deposit_percent=None, deposit_required=True,
                    requires_design=None, requires_consent=True,
                    jewelry_product_id=None, style="", piercing_type="",
                    notes=""):
        validate_choice(kind, SERVICE_KINDS, "kind")
        require_int(duration_minutes, "duration_minutes", 5, 12 * 60)
        if deposit_percent is not None:
            require_int(deposit_percent, "deposit_percent", 0, 100)
        if style:
            validate_choice(style, TATTOO_STYLES, "style")
        if piercing_type:
            validate_choice(piercing_type, PIERCING_TYPES, "piercing_type")
        if kind == "piercing" and not piercing_type:
            raise ValidationError("piercing service needs a piercing_type")
        if jewelry_product_id is not None:
            product = self._get_or_404("products", jewelry_product_id, "product")
            if product["category"] != "jewelry":
                raise ValidationError("jewelry_product_id must be jewelry")
        if requires_design is None:
            requires_design = kind in ("tattoo_hourly", "tattoo_flat", "coverup")
        values = dict(
            name=require_text(name, "name", 200), kind=kind,
            duration_minutes=duration_minutes,
            price_cents=require_cents(price_cents, "price_cents"),
            hourly_rate_cents=require_cents(
                hourly_rate_cents, "hourly_rate_cents"),
            min_charge_cents=require_cents(min_charge_cents, "min_charge_cents"),
            deposit_percent=deposit_percent,
            deposit_required=self._bool(deposit_required, "deposit_required"),
            requires_design=self._bool(requires_design, "requires_design"),
            requires_consent=self._bool(requires_consent, "requires_consent"),
            jewelry_product_id=jewelry_product_id,
            style=style or "", piercing_type=piercing_type or "",
            notes=optional_text(notes, "notes"), active=1,
            created_at=self._stamp())
        try:
            with self.store.transaction():
                row_id = self.store.insert("services", values)
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"service name already exists: {name}") from None
            raise
        return self.store.get("services", row_id)

    def update_service(self, service_id, **fields):
        service = self._get_or_404("services", service_id, "service")
        allowed = {"name", "kind", "duration_minutes", "price_cents",
                   "hourly_rate_cents", "min_charge_cents",
                   "deposit_percent", "deposit_required", "requires_design",
                   "requires_consent", "jewelry_product_id", "style",
                   "piercing_type", "notes", "active"}
        self._reject_unknown(fields, allowed)
        values = {}
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 200)
        if "kind" in fields:
            values["kind"] = validate_choice(fields["kind"], SERVICE_KINDS,
                                             "kind")
        if "duration_minutes" in fields:
            values["duration_minutes"] = require_int(
                fields["duration_minutes"], "duration_minutes", 5, 12 * 60)
        for field in ("price_cents", "hourly_rate_cents", "min_charge_cents"):
            if field in fields:
                values[field] = require_cents(fields[field], field)
        if "deposit_percent" in fields:
            percent = fields["deposit_percent"]
            values["deposit_percent"] = (
                None if percent is None else
                require_int(percent, "deposit_percent", 0, 100))
        for field in ("deposit_required", "requires_design",
                      "requires_consent", "active"):
            if field in fields:
                values[field] = self._bool(fields[field], field)
        if "jewelry_product_id" in fields:
            product_id = fields["jewelry_product_id"]
            if product_id is not None:
                product = self._get_or_404("products", product_id, "product")
                if product["category"] != "jewelry":
                    raise ValidationError(
                        "jewelry_product_id must be jewelry")
            values["jewelry_product_id"] = product_id
        if "style" in fields:
            style = fields["style"] or ""
            if style:
                validate_choice(style, TATTOO_STYLES, "style")
            values["style"] = style
        if "piercing_type" in fields:
            piercing_type = fields["piercing_type"] or ""
            if piercing_type:
                validate_choice(piercing_type, PIERCING_TYPES, "piercing_type")
            values["piercing_type"] = piercing_type
        if "notes" in fields:
            values["notes"] = optional_text(fields["notes"], "notes")
        merged = {**service, **values}
        if merged["kind"] == "piercing" and not merged["piercing_type"]:
            raise ValidationError("piercing service needs a piercing_type")
        return self._apply_update("services", service["id"], values,
                                  unique_label="service name")

    def service_price_cents(self, service, artist=None, minutes=None):
        """Estimated charge used for deposits and quotes."""
        minutes = minutes or service["duration_minutes"]
        if service["kind"] == "tattoo_hourly" or (
                service["kind"] == "coverup"
                and service["hourly_rate_cents"]):
            rate = service["hourly_rate_cents"] or (
                artist["hourly_rate_cents"] if artist else 0)
            if not rate:
                raise ValidationError("hourly service has no hourly rate")
            return hourly_charge(rate, minutes, service["min_charge_cents"])
        price = service["price_cents"]
        if service["kind"] == "piercing" and service["jewelry_product_id"]:
            jewelry = self.store.get("products", service["jewelry_product_id"])
            if jewelry:
                price += jewelry["price_cents"]
        return max(price, service["min_charge_cents"])

    def deposit_due_cents(self, service, artist=None, minutes=None):
        if not service["deposit_required"]:
            return 0
        percent = service["deposit_percent"]
        if percent is None:
            percent = self.setting_int("default_deposit_percent")
        return percent_of(self.service_price_cents(service, artist, minutes),
                          percent)

    # ---------- sterilization / compliance ----------
    def log_sterilization(self, station_id, method="autoclave", result="pass",
                          performed_on=None, operator="", notes=""):
        station = self._get_or_404("stations", station_id, "station")
        validate_choice(method, ("autoclave", "spore_test", "chemical"),
                        "method")
        validate_choice(result, ("pass", "fail"), "result")
        performed = parse_date(performed_on, "performed_on") or self.today()
        if performed > self.today():
            raise ValidationError("sterilization cannot be in the future")
        interval = (self.setting_int("spore_test_interval_days")
                    if method == "spore_test"
                    else self.setting_int("sterilization_valid_days"))
        values = dict(station_id=station["id"],
                      performed_on=performed.isoformat(), method=method,
                      result=result,
                      next_due_on=(performed + timedelta(days=interval)).isoformat(),
                      operator=optional_text(operator, "operator", 200),
                      notes=optional_text(notes, "notes"),
                      created_at=self._stamp())
        with self.store.transaction():
            row_id = self.store.insert("sterilization_logs", values)
        result = self.store.get("sterilization_logs", row_id)
        if method == "chemical":
            result["warning"] = (
                "chemical sterilization is recorded for traceability "
                "only; it does not satisfy station compliance, which "
                "requires passing autoclave and spore-test logs")
        return result

    def station_compliance(self, station, on=None):
        """Return dict with spore/sterilization status for a station."""
        on = on or self.today()
        if not station["sterilization_required"]:
            return {"required": False, "ok": True, "reason": "not required",
                    "spore_due_on": "", "sterilization_due_on": ""}
        result = {"required": True, "ok": True, "reason": "",
                  "spore_due_on": "", "sterilization_due_on": ""}
        for method, key in (("spore_test", "spore_due_on"),
                            ("autoclave", "sterilization_due_on")):
            rows = self.store.all(
                "sterilization_logs", "station_id=? AND method=?",
                (station["id"], method), order="performed_on DESC, id DESC")
            if not rows:
                result.update(ok=False, reason=f"no {method} log")
                continue
            latest = rows[0]
            result[key] = latest["next_due_on"]
            if latest["result"] != "pass":
                result.update(ok=False, reason=f"latest {method} failed")
            elif parse_date(latest["next_due_on"]) < on:
                result.update(ok=False, reason=f"{method} overdue")
        return result

    def check_station_usable(self, station, service, on=None):
        if not station["active"]:
            raise ValidationError("station is inactive")
        kind = service["kind"]
        expected = {"piercing": "piercing", "consultation": "consultation"}
        want = expected.get(kind, "tattoo")
        if station["station_type"] != want and not (
                want == "consultation"):
            raise ValidationError(
                f"service needs a {want} station, got {station['station_type']}")
        if kind != "consultation":
            compliance = self.station_compliance(station, on)
            if not compliance["ok"]:
                raise ValidationError(
                    f"station blocked: {compliance['reason']}")

    # ---------- series ----------
    def create_series(self, client_id, artist_id, title, total_sessions,
                      service_id=None, notes=""):
        client = self._get_or_404("clients", client_id, "client")
        artist = self._get_or_404("artists", artist_id, "artist")
        if service_id is not None:
            self._get_or_404("services", service_id, "service")
        require_int(total_sessions, "total_sessions", 1, 100)
        values = dict(client_id=client["id"], artist_id=artist["id"],
                      service_id=service_id,
                      title=require_text(title, "title", 300),
                      total_sessions=total_sessions, progress_percent=0,
                      status="active", notes=optional_text(notes, "notes"),
                      created_at=self._stamp())
        with self.store.transaction():
            row_id = self.store.insert("series", values)
        return self.store.get("series", row_id)

    def series_progress(self, series_id):
        series = self._get_or_404("series", series_id, "series")
        done = self.store.all(
            "appointments", "series_id=? AND status='completed'",
            (series_id,))
        return {"series_id": series_id, "title": series["title"],
                "completed_sessions": len(done),
                "total_sessions": series["total_sessions"],
                "progress_percent": series["progress_percent"],
                "status": series["status"]}

    # ---------- appointments ----------
    def _conflicts(self, starts, ends, client_id, artist_id, station_id,
                   exclude_id=None):
        # Completed appointments still occupy their original slot: the
        # work happened then, so the slot must not be re-booked.
        rows = self.store.all(
            "appointments", "status IN ('scheduled','completed')")
        found = []
        for row in rows:
            if exclude_id and row["id"] == exclude_id:
                continue
            other_start = parse_datetime(row["starts_at"])
            other_end = parse_datetime(row["ends_at"])
            if not overlaps(starts, ends, other_start, other_end):
                continue
            if row["artist_id"] == artist_id:
                found.append(f"artist busy (appointment {row['id']})")
            if station_id and row["station_id"] == station_id:
                found.append(f"station busy (appointment {row['id']})")
            if row["client_id"] == client_id:
                found.append(f"client busy (appointment {row['id']})")
        return found

    def book_appointment(self, *args, **kwargs):
        with self.store.transaction():
            return self._book_appointment_impl(*args, **kwargs)

    def _book_appointment_impl(self, client_id, artist_id, service_id, starts_at,
                         station_id=None, duration_minutes=None,
                         series_id=None, notes=""):
        client = self._get_or_404("clients", client_id, "client")
        artist = self._get_or_404("artists", artist_id, "artist")
        service = self._get_or_404("services", service_id, "service")
        if not service["active"]:
            raise ValidationError("service is inactive")
        starts = parse_datetime(starts_at, "starts_at")
        if starts < self.now():
            raise ValidationError("cannot book in the past")
        minutes = duration_minutes or service["duration_minutes"]
        require_int(minutes, "duration_minutes", 5, 12 * 60)
        ends = starts + timedelta(minutes=minutes)
        self.check_client_eligible(client, service, starts.date())
        self.check_artist_eligible(artist, service, starts.date())
        availability = json.loads(artist["availability"] or "{}")
        if not within_availability(availability, starts, ends):
            raise ValidationError("outside artist availability")
        station = None
        if station_id is not None:
            station = self._get_or_404("stations", station_id, "station")
            # Sterilization is recurring: booking checks compliance as
            # of today (future tests will be logged before the session);
            # completion re-checks on the day of work.
            self.check_station_usable(station, service, self.today())
        elif service["kind"] != "consultation":
            raise ValidationError("a station is required for this service")
        series = None
        session_number = 1
        if series_id is not None:
            series = self._get_or_404("series", series_id, "series")
            if series["client_id"] != client_id or \
                    series["artist_id"] != artist_id:
                raise ValidationError("series client/artist mismatch")
            if series["status"] != "active":
                raise ValidationError("series is not active")
            if series["service_id"] is not None and \
                    series["service_id"] != service_id:
                raise ValidationError(
                    "series is for a different service")
            existing = self.store.all(
                "appointments",
                "series_id=? AND status IN ('scheduled','completed')",
                (series_id,))
            if len(existing) >= series["total_sessions"]:
                raise ValidationError("series already has all sessions booked")
            # Smallest unused session number, so cancelling session 1
            # and re-booking reuses 1 instead of duplicating session 2.
            used = {row["session_number"] for row in existing}
            session_number = next(
                n for n in range(1, series["total_sessions"] + 2)
                if n not in used)
        conflicts = self._conflicts(starts, ends, client_id, artist_id,
                                    station_id)
        if conflicts:
            raise ConflictError("; ".join(sorted(set(conflicts))))
        deposit = self.deposit_due_cents(service, artist, minutes)
        design = "sketch" if service["requires_design"] else "not_required"
        values = dict(client_id=client_id, artist_id=artist_id,
                      station_id=station_id, service_id=service_id,
                      series_id=series_id,
                      starts_at=starts.strftime("%Y-%m-%d %H:%M"),
                      ends_at=ends.strftime("%Y-%m-%d %H:%M"),
                      status="scheduled", design_status=design,
                      deposit_required_cents=deposit, deposit_paid_cents=0,
                      forfeited_cents=0, session_number=session_number,
                      progress_percent=0, cancelled_at="",
                      notes=optional_text(notes, "notes"),
                      created_at=self._stamp())
        with self.store.transaction():
            # Re-check inside the write transaction (race safety).
            conflicts = self._conflicts(starts, ends, client_id, artist_id,
                                        station_id)
            if conflicts:
                raise ConflictError("; ".join(sorted(set(conflicts))))
            row_id = self.store.insert("appointments", values)
        return self.store.get("appointments", row_id)

    def set_design_status(self, *args, **kwargs):
        with self.store.transaction():
            return self._set_design_status_impl(*args, **kwargs)

    def _set_design_status_impl(self, appointment_id, status):
        validate_choice(status, ("sketch", "revision", "approved"),
                        "design_status")
        appt = self._get_or_404("appointments", appointment_id, "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("appointment is not scheduled")
        if appt["design_status"] == "not_required":
            raise ValidationError("this service needs no design approval")
        order = {"sketch": 0, "revision": 1, "approved": 2}
        if status != "revision" and order[status] < order[appt["design_status"]]:
            raise ValidationError("design status cannot go backwards "
                                  "except to revision")
        with self.store.transaction():
            self.store.update("appointments", appointment_id,
                              {"design_status": status})
        return self.store.get("appointments", appointment_id)

    def pay_deposit(self, *args, **kwargs):
        with self.store.transaction():
            return self._pay_deposit_impl(*args, **kwargs)

    def _pay_deposit_impl(self, appointment_id, amount_cents, method="card",
                          gift_card_code=""):
        # Only external money may pay a deposit; "deposit" itself and
        # an undebited gift card would create value from nothing.
        validate_choice(method, EXTERNAL_PAYMENT_METHODS, "method")
        require_cents(amount_cents, "amount_cents", minimum=1)
        appt = self._get_or_404("appointments", appointment_id, "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("appointment is not scheduled")
        remaining = appt["deposit_required_cents"] - appt["deposit_paid_cents"]
        if remaining <= 0:
            raise ValidationError("deposit already fully paid")
        if amount_cents > remaining:
            raise ValidationError(
                f"deposit overpayment: only {remaining} cents due")
        if method == "gift_card" and not gift_card_code:
            raise ValidationError("gift_card_code is required")
        if method != "gift_card" and gift_card_code:
            raise ValidationError("gift_card_code only with method gift_card")
        with self.store.transaction():
            if method == "gift_card":
                self._debit_gift_card(gift_card_code, amount_cents)
            self.store.update("appointments", appointment_id, {
                "deposit_paid_cents": appt["deposit_paid_cents"] + amount_cents})
            self.store.insert("deposit_ledger", dict(
                appointment_id=appointment_id, client_id=appt["client_id"],
                amount_cents=amount_cents, kind="paid",
                notes=method, created_at=self._stamp()))
        return self.store.get("appointments", appointment_id)

    def _deposit_balance(self, appointment_id):
        rows = self.store.all("deposit_ledger", "appointment_id=?",
                              (appointment_id,))
        return sum(r["amount_cents"] for r in rows)

    def cancel_appointment(self, *args, **kwargs):
        with self.store.transaction():
            return self._cancel_appointment_impl(*args, **kwargs)

    def _cancel_appointment_impl(self, appointment_id, cancelled_at=None,
                           reason=""):
        appt = self._get_or_404("appointments", appointment_id, "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("appointment is not scheduled")
        when = parse_datetime(cancelled_at, "cancelled_at") \
            if cancelled_at else self.now()
        # Backdating must not defeat late-cancel forfeiture: the
        # cancellation cannot predate the booking record or be in
        # the future.
        if when > self.now():
            raise ValidationError("cancelled_at is in the future")
        created = parse_datetime(appt["created_at"]) \
            if appt["created_at"] else None
        if created and when < created:
            raise ValidationError(
                "cancelled_at is before the appointment was booked")
        starts = parse_datetime(appt["starts_at"])
        hours_before = (starts - when).total_seconds() / 3600
        late = hours_before < self.setting_int("cancel_window_hours")
        # Base refund/forfeiture on the remaining ledger balance, not
        # deposit_paid_cents: money already applied to an invoice (or
        # otherwise settled) must not be refunded/forfeited twice.
        balance = max(self._deposit_balance(appointment_id), 0)
        forfeited = percent_of(
            balance,
            self.setting_int("late_cancel_forfeit_percent")) if late else 0
        refunded = balance - forfeited
        with self.store.transaction():
            self.store.update("appointments", appointment_id, {
                "status": "cancelled", "forfeited_cents": forfeited,
                "cancelled_at": when.strftime("%Y-%m-%d %H:%M"),
                "notes": (appt["notes"] + " " + optional_text(reason, "reason")).strip()})
            if forfeited:
                self.store.insert("deposit_ledger", dict(
                    appointment_id=appointment_id, client_id=appt["client_id"],
                    amount_cents=-forfeited, kind="forfeited",
                    notes="late cancellation", created_at=self._stamp()))
            if refunded:
                self.store.insert("deposit_ledger", dict(
                    appointment_id=appointment_id, client_id=appt["client_id"],
                    amount_cents=-refunded, kind="refunded",
                    notes="cancellation refund", created_at=self._stamp()))
        result = self.store.get("appointments", appointment_id)
        result["late_cancellation"] = late
        result["refunded_cents"] = refunded
        return result

    def mark_no_show(self, *args, **kwargs):
        with self.store.transaction():
            return self._mark_no_show_impl(*args, **kwargs)

    def _mark_no_show_impl(self, appointment_id):
        appt = self._get_or_404("appointments", appointment_id, "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("appointment is not scheduled")
        if parse_datetime(appt["starts_at"]) > self.now():
            raise ValidationError("appointment has not started yet")
        balance = max(self._deposit_balance(appointment_id), 0)
        forfeited = percent_of(balance,
                               self.setting_int("no_show_forfeit_percent"))
        refunded = balance - forfeited
        with self.store.transaction():
            self.store.update("appointments", appointment_id, {
                "status": "no_show", "forfeited_cents": forfeited,
                "cancelled_at": self._stamp()})
            if forfeited:
                self.store.insert("deposit_ledger", dict(
                    appointment_id=appointment_id, client_id=appt["client_id"],
                    amount_cents=-forfeited, kind="forfeited",
                    notes="no-show", created_at=self._stamp()))
            if refunded:
                self.store.insert("deposit_ledger", dict(
                    appointment_id=appointment_id, client_id=appt["client_id"],
                    amount_cents=-refunded, kind="refunded",
                    notes="no-show refund", created_at=self._stamp()))
        return self.store.get("appointments", appointment_id)

    def reschedule_appointment(self, *args, **kwargs):
        with self.store.transaction():
            return self._reschedule_appointment_impl(*args, **kwargs)

    def _reschedule_appointment_impl(self, appointment_id, new_starts_at,
                               duration_minutes=None):
        appt = self._get_or_404("appointments", appointment_id, "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("appointment is not scheduled")
        starts = parse_datetime(new_starts_at, "starts_at")
        if starts < self.now():
            raise ValidationError("cannot reschedule into the past")
        old_minutes = int((parse_datetime(appt["ends_at"])
                           - parse_datetime(appt["starts_at"])).total_seconds() // 60)
        minutes = duration_minutes or old_minutes
        require_int(minutes, "duration_minutes", 5, 12 * 60)
        ends = starts + timedelta(minutes=minutes)
        artist = self._get_or_404("artists", appt["artist_id"], "artist")
        client = self._get_or_404("clients", appt["client_id"], "client")
        service = self._get_or_404("services", appt["service_id"], "service")
        # Same eligibility gates as booking, evaluated for the new
        # date: consent/certification may expire before it.
        self.check_client_eligible(client, service, starts.date())
        self.check_artist_eligible(artist, service, starts.date())
        availability = json.loads(artist["availability"] or "{}")
        if not within_availability(availability, starts, ends):
            raise ValidationError("outside artist availability")
        if appt["station_id"]:
            station = self._get_or_404("stations", appt["station_id"],
                                       "station")
            self.check_station_usable(station, service, self.today())
        conflicts = self._conflicts(starts, ends, appt["client_id"],
                                    appt["artist_id"], appt["station_id"],
                                    exclude_id=appointment_id)
        if conflicts:
            raise ConflictError("; ".join(sorted(set(conflicts))))
        # Duration changes reprice the deposit; any shortfall must be
        # topped up before completion (existing completion gate).
        deposit_required = self.deposit_due_cents(service, artist, minutes)
        with self.store.transaction():
            self.store.update("appointments", appointment_id, {
                "starts_at": starts.strftime("%Y-%m-%d %H:%M"),
                "ends_at": ends.strftime("%Y-%m-%d %H:%M"),
                "deposit_required_cents": deposit_required})
        return self.store.get("appointments", appointment_id)

    def complete_appointment(self, *args, **kwargs):
        with self.store.transaction():
            return self._complete_appointment_impl(*args, **kwargs)

    def _complete_appointment_impl(self, appointment_id, needle_lot="",
                             ink_lots="", jewelry_product_id=None,
                             aftercare_issued=True, progress_percent=None,
                             notes="", substances=""):
        appt = self._get_or_404("appointments", appointment_id, "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("appointment is not scheduled")
        # Work cannot be completed before it happens (60-minute grace
        # for early arrivals); otherwise the future slot frees up for
        # double-booking and healing/touch-up clocks start early.
        starts = parse_datetime(appt["starts_at"])
        if self.now() < starts - timedelta(minutes=60):
            raise ValidationError(
                "appointment has not started yet; cannot complete "
                f"before {appt['starts_at']}")
        service = self._get_or_404("services", appt["service_id"], "service")
        client = self._get_or_404("clients", appt["client_id"], "client")
        artist = self._get_or_404("artists", appt["artist_id"], "artist")
        # Re-check gates at the chair, not only at booking time.
        self.check_client_eligible(client, service, self.today())
        self.check_artist_eligible(artist, service, self.today())
        if service["requires_design"] and appt["design_status"] != "approved":
            raise ValidationError("design must be approved before tattoo work")
        if appt["deposit_paid_cents"] < appt["deposit_required_cents"]:
            raise ValidationError("deposit must be fully paid before work starts")
        if service["kind"] in ("tattoo_hourly", "tattoo_flat", "coverup",
                               "touchup", "piercing"):
            if not optional_text(needle_lot, "needle_lot", 200):
                raise ValidationError(
                    "single-use needle lot number is required for traceability")
        # A positive patch test for a substance actually being used
        # blocks the work. Pass substances="red ink,black ink" (the
        # substances, not lot numbers) to enable this check.
        for substance in [s.strip() for s in
                          optional_text(substances, "substances", 500).split(",")
                          if s.strip()]:
            if self.patch_test_status(client["id"], substance) == "positive":
                raise ValidationError(
                    f"positive patch test for {substance}; "
                    "do not use this substance")
        if appt["station_id"] and service["kind"] != "consultation":
            station = self._get_or_404("stations", appt["station_id"], "station")
            self.check_station_usable(station, service, self.today())
        jewelry_id = jewelry_product_id or service["jewelry_product_id"]
        jewelry = None
        if service["kind"] == "piercing" and jewelry_id:
            jewelry = self._get_or_404("products", jewelry_id, "product")
            if jewelry["category"] != "jewelry":
                raise ValidationError("jewelry_product_id must be jewelry")
            if not jewelry["sterilized"]:
                raise ValidationError("piercing jewelry must be sterilized")
            if jewelry["stock_qty"] < 1:
                raise ConflictError("jewelry out of stock")
        if progress_percent is not None:
            require_int(progress_percent, "progress_percent", 0, 100)
        with self.store.transaction():
            self.store.update("appointments", appointment_id, {
                "status": "completed",
                "progress_percent": progress_percent
                if progress_percent is not None else appt["progress_percent"]})
            self.store.insert("session_records", dict(
                appointment_id=appointment_id,
                needle_lot=optional_text(needle_lot, "needle_lot", 200),
                ink_lots=optional_text(ink_lots, "ink_lots", 500),
                jewelry_product_id=jewelry_id if jewelry else None,
                aftercare_issued=self._bool(aftercare_issued, "aftercare_issued"),
                completed_at=self._stamp(),
                notes=optional_text(notes, "notes"),
                created_at=self._stamp()))
            if jewelry:
                self._adjust_stock(jewelry["id"], -1, "piercing jewelry",
                                   f"appointment:{appointment_id}")
            if service["kind"] != "consultation":
                for days_key, kind in (("healing_check_1_days", "healing-2w"),
                                       ("healing_check_2_days", "healing-6w")):
                    due = self.today() + timedelta(
                        days=self.setting_int(days_key))
                    self.store.insert("followups", dict(
                        client_id=appt["client_id"],
                        appointment_id=appointment_id,
                        due_on=due.isoformat(), kind=kind, status="pending",
                        notes="", created_at=self._stamp()))
            if appt["series_id"]:
                series = self.store.get("series", appt["series_id"])
                new_progress = progress_percent if progress_percent is not None \
                    else series["progress_percent"]
                done = len(self.store.all(
                    "appointments",
                    "series_id=? AND status='completed'", (appt["series_id"],)))
                status = "completed" if (done >= series["total_sessions"]
                                         or new_progress >= 100) else "active"
                self.store.update("series", appt["series_id"], {
                    "progress_percent": new_progress, "status": status})
        return self.store.get("appointments", appointment_id)

    def touchup_price_cents(self, client_id, original_appointment_id,
                             service_id):
        """Free inside the touch-up window, list price after it."""
        original = self._get_or_404("appointments", original_appointment_id,
                                    "appointment")
        service = self._get_or_404("services", service_id, "service")
        if service["kind"] != "touchup":
            raise ValidationError("service is not a touch-up")
        if original["client_id"] != client_id:
            raise ValidationError("original appointment belongs to another client")
        if original["status"] != "completed":
            raise ValidationError("original appointment is not completed")
        record = self.store.all("session_records", "appointment_id=?",
                                (original_appointment_id,))
        completed_on = (parse_date(record[0]["completed_at"][:10])
                        if record else parse_datetime(original["starts_at"]).date())
        age_days = (self.today() - completed_on).days
        free = age_days <= self.setting_int("touchup_free_days")
        return {"free": free, "days_since_original": age_days,
                "price_cents": 0 if free else service["price_cents"]}

    # ---------- follow-ups / incidents ----------
    def complete_followup(self, *args, **kwargs):
        with self.store.transaction():
            return self._complete_followup_impl(*args, **kwargs)

    def _complete_followup_impl(self, followup_id, notes=""):
        followup = self._get_or_404("followups", followup_id, "followup")
        if followup["status"] != "pending":
            raise ValidationError("follow-up is not pending")
        with self.store.transaction():
            self.store.update("followups", followup_id, {
                "status": "done", "notes": optional_text(notes, "notes")})
        return self.store.get("followups", followup_id)

    def log_incident(self, client_id, description, severity="minor",
                     appointment_id=None, occurred_on=None,
                     action_taken=""):
        client = self._get_or_404("clients", client_id, "client")
        validate_choice(severity, ("minor", "moderate", "severe"), "severity")
        if appointment_id is not None:
            self._get_or_404("appointments", appointment_id, "appointment")
        occurred = parse_date(occurred_on, "occurred_on") or self.today()
        if occurred > self.today():
            raise ValidationError("incident cannot be in the future")
        values = dict(client_id=client["id"], appointment_id=appointment_id,
                      occurred_on=occurred.isoformat(), severity=severity,
                      description=require_text(description, "description"),
                      action_taken=optional_text(action_taken, "action_taken"),
                      resolved=0, created_at=self._stamp())
        with self.store.transaction():
            row_id = self.store.insert("incidents", values)
        return self.store.get("incidents", row_id)

    def resolve_incident(self, *args, **kwargs):
        with self.store.transaction():
            return self._resolve_incident_impl(*args, **kwargs)

    def _resolve_incident_impl(self, incident_id):
        incident = self._get_or_404("incidents", incident_id, "incident")
        if incident["resolved"]:
            raise ValidationError("incident already resolved")
        with self.store.transaction():
            self.store.update("incidents", incident_id, {"resolved": 1})
        return self.store.get("incidents", incident_id)

    # ---------- inventory ----------
    def add_product(self, sku, name, category="other", price_cents=0,
                    cost_cents=0, stock_qty=0, low_stock_threshold=0,
                    material="", gauge="", sterilized=False):
        validate_choice(category, PRODUCT_CATEGORIES, "category")
        if material:
            validate_choice(material, JEWELRY_MATERIALS, "material")
        if category == "jewelry" and not material:
            raise ValidationError("jewelry needs a material")
        values = dict(sku=require_text(sku, "sku", 100),
                      name=require_text(name, "name", 300), category=category,
                      material=material or "",
                      gauge=optional_text(gauge, "gauge", 40),
                      sterilized=self._bool(sterilized, "sterilized"),
                      price_cents=require_cents(price_cents, "price_cents"),
                      cost_cents=require_cents(cost_cents, "cost_cents"),
                      stock_qty=require_int(stock_qty, "stock_qty", 0, 10**7),
                      low_stock_threshold=require_int(
                          low_stock_threshold, "low_stock_threshold", 0, 10**7),
                      active=1, created_at=self._stamp())
        try:
            with self.store.transaction():
                row_id = self.store.insert("products", values)
                if values["stock_qty"]:
                    self.store.insert("stock_movements", dict(
                        product_id=row_id, delta=values["stock_qty"],
                        reason="initial stock", ref="",
                        created_at=self._stamp()))
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"SKU already exists: {sku}") from None
            raise
        return self.store.get("products", row_id)

    def update_product(self, product_id, **fields):
        """Update a product. Stock quantity is changed via adjust_stock
        only, so every stock change keeps a movement record."""
        product = self._get_or_404("products", product_id, "product")
        allowed = {"sku", "name", "category", "material", "gauge",
                   "sterilized", "price_cents", "cost_cents",
                   "low_stock_threshold", "active"}
        self._reject_unknown(fields, allowed)
        values = {}
        if "sku" in fields:
            values["sku"] = require_text(fields["sku"], "sku", 100)
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 300)
        if "category" in fields:
            values["category"] = validate_choice(
                fields["category"], PRODUCT_CATEGORIES, "category")
        if "material" in fields:
            material = fields["material"] or ""
            if material:
                validate_choice(material, JEWELRY_MATERIALS, "material")
            values["material"] = material
        if "gauge" in fields:
            values["gauge"] = optional_text(fields["gauge"], "gauge", 40)
        if "sterilized" in fields:
            values["sterilized"] = self._bool(fields["sterilized"],
                                              "sterilized")
        for field in ("price_cents", "cost_cents"):
            if field in fields:
                values[field] = require_cents(fields[field], field)
        if "low_stock_threshold" in fields:
            values["low_stock_threshold"] = require_int(
                fields["low_stock_threshold"], "low_stock_threshold",
                0, 10**7)
        if "active" in fields:
            values["active"] = self._bool(fields["active"], "active")
        merged = {**product, **values}
        if merged["category"] == "jewelry" and not merged["material"]:
            raise ValidationError("jewelry needs a material")
        return self._apply_update("products", product["id"], values,
                                  unique_label="SKU")

    def _adjust_stock(self, product_id, delta, reason, ref=""):
        product = self.store.get("products", product_id)
        new_qty = product["stock_qty"] + delta
        if new_qty < 0:
            raise ConflictError(
                f"insufficient stock for {product['sku']}: "
                f"have {product['stock_qty']}, need {-delta}")
        self.store.update("products", product_id, {"stock_qty": new_qty})
        self.store.insert("stock_movements", dict(
            product_id=product_id, delta=delta,
            reason=optional_text(reason, "reason", 200), ref=ref,
            created_at=self._stamp()))
        return new_qty

    def adjust_stock(self, product_id, delta, reason="adjustment"):
        self._get_or_404("products", product_id, "product")
        require_int(delta, "delta", -10**7, 10**7)
        if delta == 0:
            raise ValidationError("delta cannot be zero")
        with self.store.transaction():
            self._adjust_stock(product_id, delta, reason)
        return self.store.get("products", product_id)

    def low_stock(self):
        return [p for p in self.store.all("products", "active=1")
                if p["stock_qty"] <= p["low_stock_threshold"]]

    # ---------- quotes ----------
    def create_quote(self, client_id, estimated_minutes, hourly_rate_cents=0,
                     artist_id=None, service_id=None, size_cm2=0,
                     description=""):
        client = self._get_or_404("clients", client_id, "client")
        artist = None
        if artist_id is not None:
            artist = self._get_or_404("artists", artist_id, "artist")
        service = None
        if service_id is not None:
            service = self._get_or_404("services", service_id, "service")
        require_int(estimated_minutes, "estimated_minutes", 5, 100 * 60)
        require_int(size_cm2, "size_cm2", 0, 100000)
        rate = hourly_rate_cents or (service["hourly_rate_cents"] if service else 0) \
            or (artist["hourly_rate_cents"] if artist else 0)
        require_cents(rate, "hourly_rate_cents", minimum=1)
        min_charge = service["min_charge_cents"] if service else 0
        center = hourly_charge(rate, estimated_minutes, min_charge)
        spread = percent_of(center, self.setting_int("quote_range_percent"))
        values = dict(client_id=client["id"], artist_id=artist_id,
                      service_id=service_id,
                      description=optional_text(description, "description"),
                      size_cm2=size_cm2, estimated_minutes=estimated_minutes,
                      hourly_rate_cents=rate,
                      low_cents=max(center - spread, min_charge),
                      high_cents=center + spread, status="open",
                      created_at=self._stamp())
        with self.store.transaction():
            row_id = self.store.insert("quotes", values)
        result = self.store.get("quotes", row_id)
        result["center_cents"] = center
        return result

    def set_quote_status(self, *args, **kwargs):
        with self.store.transaction():
            return self._set_quote_status_impl(*args, **kwargs)

    def _set_quote_status_impl(self, quote_id, status):
        validate_choice(status, ("open", "accepted", "declined", "expired"),
                        "status")
        quote = self._get_or_404("quotes", quote_id, "quote")
        if quote["status"] != "open":
            raise ValidationError("quote is not open")
        with self.store.transaction():
            self.store.update("quotes", quote_id, {"status": status})
        return self.store.get("quotes", quote_id)

    # ---------- gift cards ----------
    def create_gift_card(self, code, amount_cents, expires_on=""):
        require_cents(amount_cents, "amount_cents", minimum=1)
        expires = parse_date(expires_on, "expires_on")
        if expires and expires < self.today():
            raise ValidationError("gift card expiry is already in the past")
        values = dict(code=require_text(code, "code", 100),
                      initial_cents=amount_cents, balance_cents=amount_cents,
                      status="active",
                      expires_on=expires.isoformat() if expires else "",
                      created_at=self._stamp())
        try:
            with self.store.transaction():
                row_id = self.store.insert("gift_cards", values)
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"gift card code already exists: {code}") from None
            raise
        return self.store.get("gift_cards", row_id)

    def gift_card_by_code(self, code):
        rows = self.store.all("gift_cards", "code=?", (require_text(code, "code", 100),))
        if not rows:
            raise NotFoundError(f"gift card {code} not found")
        return rows[0]

    def _debit_gift_card(self, code, amount_cents):
        """Validate and debit a gift card. Caller holds the write
        transaction, so balance check + debit are atomic against
        concurrent connections. Expiry is judged against today, never
        a caller-supplied backdated payment date."""
        card = self.gift_card_by_code(code)
        if card["status"] != "active":
            raise ValidationError("gift card is not active")
        expires = parse_date(card["expires_on"])
        if expires and expires < self.today():
            raise ValidationError("gift card has expired")
        if card["balance_cents"] < amount_cents:
            raise ValidationError("gift card balance is too low")
        new_balance = card["balance_cents"] - amount_cents
        self.store.update("gift_cards", card["id"], {
            "balance_cents": new_balance,
            "status": "active" if new_balance > 0 else "redeemed"})
        return {**card, "balance_cents": new_balance}

    # ---------- invoices / payments ----------
    def create_invoice(self, *args, **kwargs):
        with self.store.transaction():
            return self._create_invoice_impl(*args, **kwargs)

    def _create_invoice_impl(self, client_id, lines, appointment_id=None,
                       apply_deposit=False, issued_on=None, notes=""):
        """lines: [{description, qty, unit_price_cents, product_id?, artist_id?}]"""
        client = self._get_or_404("clients", client_id, "client")
        if not isinstance(lines, list) or not lines:
            raise ValidationError("invoice needs at least one line")
        appt = None
        if appointment_id is not None:
            appt = self._get_or_404("appointments", appointment_id, "appointment")
            if appt["client_id"] != client_id:
                raise ValidationError("appointment belongs to another client")
        cleaned = []
        subtotal = 0
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError("each invoice line must be an object")
            qty = require_int(line.get("qty", 1), "qty", 1, 10000)
            unit = require_cents(line.get("unit_price_cents", 0),
                                 "unit_price_cents")
            product_id = line.get("product_id")
            if product_id is not None:
                product = self._get_or_404("products", product_id, "product")
                if not product["active"]:
                    raise ValidationError(
                        f"product {product['sku']} is inactive")
                if product["stock_qty"] < qty:
                    raise ConflictError(f"insufficient stock for {product['sku']}")
            artist_id = line.get("artist_id")
            if artist_id is not None:
                self._get_or_404("artists", artist_id, "artist")
            total = qty * unit
            subtotal += total
            cleaned.append(dict(
                description=require_text(line.get("description", ""),
                                         "description", 300),
                qty=qty, unit_price_cents=unit, line_total_cents=total,
                product_id=product_id, artist_id=artist_id))
        issued = parse_date(issued_on, "issued_on") or self.today()
        if issued > self.today():
            raise ValidationError("issued_on is in the future")
        vat_bps = self.setting_int("vat_bps")
        vat = vat_on(subtotal, vat_bps)
        total_cents = subtotal + vat
        deposit_applied = 0
        if apply_deposit:
            if appt is None:
                raise ValidationError("apply_deposit needs an appointment")
            # A deposit may only settle the final invoice once the
            # work is done; applying it while the appointment can
            # still be cancelled would let the same money be both
            # credited and refunded/forfeited.
            if appt["status"] != "completed":
                raise ValidationError(
                    "deposit can only be applied after the appointment "
                    "is completed")
            available = self._deposit_balance(appointment_id)
            if available <= 0:
                raise ValidationError("no deposit balance to apply")
            deposit_applied = min(available, total_cents)
        due = issued + timedelta(days=self.setting_int("invoice_due_days"))
        with self.store.transaction():
            invoice_id = self.store.insert("invoices", dict(
                client_id=client["id"], appointment_id=appointment_id,
                issued_on=issued.isoformat(), due_on=due.isoformat(),
                # Zero-total invoices, and invoices fully covered by
                # the applied deposit, are paid at birth.
                status="paid" if deposit_applied >= total_cents else "issued",
                subtotal_cents=subtotal, vat_bps=vat_bps,
                vat_cents=vat, total_cents=total_cents,
                deposit_applied_cents=deposit_applied,
                notes=optional_text(notes, "notes"),
                created_at=self._stamp()))
            for line in cleaned:
                self.store.insert("invoice_lines",
                                  dict(invoice_id=invoice_id, **line))
                if line["product_id"]:
                    self._adjust_stock(line["product_id"], -line["qty"],
                                       "invoice sale", f"invoice:{invoice_id}")
            if deposit_applied:
                self.store.insert("deposit_ledger", dict(
                    appointment_id=appointment_id, client_id=client_id,
                    amount_cents=-deposit_applied, kind="applied",
                    notes=f"invoice:{invoice_id}", created_at=self._stamp()))
                self.store.insert("payments", dict(
                    invoice_id=invoice_id, client_id=client_id,
                    gift_card_id=None, amount_cents=deposit_applied,
                    method="deposit", kind="deposit",
                    paid_on=issued.isoformat(), notes="deposit applied",
                    created_at=self._stamp()))
        return self.invoice_with_balance(invoice_id)

    def invoice_paid_cents(self, invoice_id):
        rows = self.store.all("payments", "invoice_id=?", (invoice_id,))
        return sum(r["amount_cents"] for r in rows)

    def invoice_with_balance(self, invoice_id):
        invoice = self._get_or_404("invoices", invoice_id, "invoice")
        paid = self.invoice_paid_cents(invoice_id)
        invoice["paid_cents"] = paid
        invoice["balance_cents"] = invoice["total_cents"] - paid
        invoice["lines"] = self.store.all("invoice_lines", "invoice_id=?",
                                          (invoice_id,))
        return invoice

    def record_payment(self, *args, **kwargs):
        with self.store.transaction():
            return self._record_payment_impl(*args, **kwargs)

    def _record_payment_impl(self, invoice_id, amount_cents, method="cash",
                       gift_card_code="", paid_on=None, notes=""):
        invoice = self._get_or_404("invoices", invoice_id, "invoice")
        if invoice["status"] == "void":
            raise ValidationError("invoice is void")
        # "deposit" is not a payment method here: deposit application
        # has its own ledger path, otherwise an invoice could be
        # "paid" with money that never existed.
        validate_choice(method, EXTERNAL_PAYMENT_METHODS, "method")
        require_cents(amount_cents, "amount_cents", minimum=1)
        balance = invoice["total_cents"] - self.invoice_paid_cents(invoice_id)
        if balance <= 0:
            raise ValidationError("invoice is already fully paid")
        if amount_cents > balance:
            raise ValidationError(f"overpayment: balance is {balance} cents")
        paid = parse_date(paid_on, "paid_on") or self.today()
        if paid > self.today():
            raise ValidationError("paid_on is in the future")
        issued = parse_date(invoice["issued_on"])
        if issued and paid < issued:
            raise ValidationError("paid_on is before the invoice was issued")
        if method == "gift_card" and not gift_card_code:
            raise ValidationError("gift_card_code is required")
        if method != "gift_card" and gift_card_code:
            raise ValidationError("gift_card_code only with method gift_card")
        with self.store.transaction():
            gift_card = None
            if method == "gift_card":
                # Expiry judged against today inside the debit, so a
                # backdated paid_on cannot revive an expired card.
                gift_card = self._debit_gift_card(gift_card_code, amount_cents)
            payment_id = self.store.insert("payments", dict(
                invoice_id=invoice_id, client_id=invoice["client_id"],
                gift_card_id=gift_card["id"] if gift_card else None,
                amount_cents=amount_cents, method=method, kind="payment",
                paid_on=paid.isoformat(),
                notes=optional_text(notes, "notes"),
                created_at=self._stamp()))
            new_paid = self.invoice_paid_cents(invoice_id)
            if new_paid >= invoice["total_cents"]:
                self.store.update("invoices", invoice_id, {"status": "paid"})
        result = self.invoice_with_balance(invoice_id)
        result["payment_id"] = payment_id
        return result

    def void_invoice(self, *args, **kwargs):
        with self.store.transaction():
            return self._void_invoice_impl(*args, **kwargs)

    def _refundable_cents(self, payment):
        refunded = -sum(
            r["amount_cents"] for r in self.store.all(
                "payments", "refund_of_payment_id=?", (payment["id"],)))
        return payment["amount_cents"] - refunded

    def _reverse_payment(self, payment, amount_cents, reason):
        """Insert a negative refund row and restore gift-card /
        deposit balances. Caller holds the write transaction."""
        invoice = self.store.get("invoices", payment["invoice_id"])
        refund_id = self.store.insert("payments", dict(
            invoice_id=payment["invoice_id"],
            client_id=payment["client_id"],
            gift_card_id=payment["gift_card_id"],
            amount_cents=-amount_cents, method=payment["method"],
            kind="refund", paid_on=self.today().isoformat(),
            notes=optional_text(reason, "reason", 500),
            refund_of_payment_id=payment["id"],
            created_at=self._stamp()))
        if payment["gift_card_id"]:
            card = self.store.get("gift_cards", payment["gift_card_id"])
            new_balance = card["balance_cents"] + amount_cents
            if new_balance > card["initial_cents"]:
                raise ValidationError(
                    "refund would exceed the gift card's initial value")
            self.store.update("gift_cards", card["id"], {
                "balance_cents": new_balance, "status": "active"})
        if payment["method"] == "deposit":
            if not invoice or not invoice["appointment_id"]:
                raise ValidationError(
                    "deposit payment has no appointment to restore to")
            self.store.insert("deposit_ledger", dict(
                appointment_id=invoice["appointment_id"],
                client_id=payment["client_id"],
                amount_cents=amount_cents, kind="restored",
                notes=f"invoice:{invoice['id']} refund",
                created_at=self._stamp()))
        return refund_id

    def refund_payment(self, payment_id, amount_cents=None, reason=""):
        """Refund (part of) one payment: negative payment row, gift
        card / deposit balance restored, invoice reopens if needed."""
        with self.store.transaction():
            payment = self._get_or_404("payments", payment_id, "payment")
            if payment["kind"] == "refund" or payment["amount_cents"] <= 0:
                raise ValidationError("only a payment can be refunded")
            invoice = self._get_or_404("invoices", payment["invoice_id"],
                                       "invoice")
            if invoice["status"] == "void":
                raise ValidationError(
                    "invoice is void; its payments were already reversed")
            refundable = self._refundable_cents(payment)
            if refundable <= 0:
                raise ValidationError("payment already fully refunded")
            amount = refundable if amount_cents is None else require_cents(
                amount_cents, "amount_cents", minimum=1)
            if amount > refundable:
                raise ValidationError(
                    f"refund exceeds refundable balance {refundable} cents")
            refund_id = self._reverse_payment(payment, amount, reason)
            if invoice["status"] == "paid" and \
                    self.invoice_paid_cents(invoice["id"]) < invoice["total_cents"]:
                self.store.update("invoices", invoice["id"],
                                  {"status": "issued"})
            result = self.invoice_with_balance(invoice["id"])
            result["refund_payment_id"] = refund_id
            result["refunded_cents"] = amount
            return result

    def _void_invoice_impl(self, invoice_id, refund_payments=False,
                           reason=""):
        invoice = self._get_or_404("invoices", invoice_id, "invoice")
        if invoice["status"] == "void":
            raise ValidationError("invoice already void")
        originals = [p for p in self.store.all(
            "payments", "invoice_id=?", (invoice_id,))
            if p["kind"] != "refund" and p["amount_cents"] > 0]
        outstanding = sum(self._refundable_cents(p) for p in originals)
        if outstanding > 0 and not refund_payments:
            raise ValidationError(
                "cannot void an invoice with payments; pass "
                "refund_payments=True to void with reversal")
        refunded = 0
        with self.store.transaction():
            if refund_payments:
                for payment in originals:
                    amount = self._refundable_cents(payment)
                    if amount > 0:
                        self._reverse_payment(
                            payment, amount,
                            reason or "invoice void reversal")
                        refunded += amount
            for line in self.store.all("invoice_lines", "invoice_id=?",
                                       (invoice_id,)):
                if line["product_id"]:
                    self._adjust_stock(line["product_id"], line["qty"],
                                       "invoice void restock",
                                       f"invoice:{invoice_id}")
            audit = (invoice["notes"] + " [voided"
                     + (f": {optional_text(reason, 'reason', 500)}"
                        if reason else "") + "]").strip()
            self.store.update("invoices", invoice_id,
                              {"status": "void", "notes": audit})
        result = self.invoice_with_balance(invoice_id)
        result["refunded_cents"] = refunded
        return result

    def sell_product(self, *args, **kwargs):
        with self.store.transaction():
            return self._sell_product_impl(*args, **kwargs)

    def _sell_product_impl(self, client_id, product_id, qty=1, method="cash",
                           gift_card_code=""):
        """Retail sale (aftercare/jewelry) as a paid invoice.

        The public wrapper holds one write transaction across invoice
        creation (stock decrement) and payment, so a failed payment
        (e.g. missing gift-card code) rolls the whole sale back.
        """
        validate_choice(method, EXTERNAL_PAYMENT_METHODS, "method")
        if method == "gift_card" and not gift_card_code:
            raise ValidationError("gift_card_code is required")
        if method != "gift_card" and gift_card_code:
            raise ValidationError("gift_card_code only with method gift_card")
        product = self._get_or_404("products", product_id, "product")
        if not product["active"]:
            raise ValidationError(f"product {product['sku']} is inactive")
        invoice = self.create_invoice(client_id, [dict(
            description=product["name"], qty=qty,
            unit_price_cents=product["price_cents"], product_id=product_id)])
        if invoice["total_cents"] > 0:
            invoice = self.record_payment(
                invoice["id"], invoice["total_cents"], method=method,
                gift_card_code=gift_card_code)
        return invoice

    # ---------- listing helpers ----------
    def list_clients(self):
        return self.store.all("clients", order="name, id")

    def list_artists(self):
        return self.store.all("artists", order="name, id")

    def list_stations(self):
        return self.store.all("stations", order="name, id")

    def list_services(self):
        return self.store.all("services", order="name, id")

    def list_products(self):
        return self.store.all("products", order="name, id")

    def list_appointments(self, status=""):
        if status:
            validate_choice(status, ("scheduled", "completed", "cancelled",
                                     "no_show"), "status")
            return self.store.all("appointments", "status=?", (status,),
                                  order="starts_at, id")
        return self.store.all("appointments", order="starts_at, id")
