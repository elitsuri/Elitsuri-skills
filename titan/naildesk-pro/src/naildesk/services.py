"""Business logic for NailDesk Pro.

Every mutating method runs in one BEGIN IMMEDIATE transaction, so a
booking, deposit, completion, membership redemption or payment can
never half-apply. For check-then-write operations the public method
is a thin wrapper that opens the write transaction BEFORE any
balance/status check runs; the body lives in the matching
``_<name>_impl`` method and its own transaction block becomes a
nested savepoint.

Rules enforced here (not just in the UI): allergy/chemical matching,
fungal-infection and open-wound refusal, diabetes/neuropathy/
poor-circulation pedicure clearance gate, under-16 acrylic/gel
guardian-consent policy with an absolute chemical age floor, consent
validity, technician skill/certification/availability/days-off,
station type, UV/LED lamp bulb-hour and maintenance/filter blocking,
tool-sterilization freshness, technician/station/client overlap
(buffers included), deposits with late-cancel/no-show forfeiture,
recurring fill-ins, waitlist, membership credits debited exactly
once per visit, stock never below zero, expired chemical/retail
stock blocked, invoice/payment/gift-card money integrity, and
commission computed only on money actually collected.
"""
from __future__ import annotations

import json
import secrets
from datetime import timedelta

from .domain import (
    ALLERGENS, CHEMICAL_KINDS, ENHANCEMENT_KINDS,
    EXTERNAL_PAYMENT_METHODS, KIND_CHEMICALS, KIND_SKILL, KIND_STATION,
    LAMP_KINDS, MAINTENANCE_KINDS, MEDICAL_FLAGS, NAIL_SHAPES,
    PEDICURE_CAUTION_FLAGS, PRODUCT_CATEGORIES, REFUSAL_FLAGS,
    SERVICE_KINDS, SETTING_INT_RANGES, SETTING_TEXT_KEYS, STATION_TYPES,
    STERILIZATION_METHODS, TECHNICIAN_SKILLS, age_on, bps_of,
    optional_text, overlaps, parse_date, parse_datetime, percent_of,
    require_cents, require_int, require_text, split_csv,
    validate_availability, validate_choice, validate_csv_choices,
    validate_days_off, validate_email, vat_on, within_availability)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class NailService:
    def __init__(self, db_path="naildesk.db", clock=None, store=None):
        self.store = store or Store(db_path)
        self._clock = clock or __import__("datetime").datetime.now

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
        # Cap at SQLite's int64 range so hostile huge IDs fail as a
        # clean validation error instead of an OverflowError traceback.
        require_int(row_id, f"{label}_id", 1, 9_223_372_036_854_775_807)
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
                   allergies="", medical_flags="", medical_clearance=False,
                   guardian_name="", guardian_consent=False,
                   consent_signed_on="", preferred_shape="",
                   preferred_colors="", preferred_technician_id=None,
                   notes=""):
        dob = parse_date(date_of_birth, "date_of_birth")
        if dob and dob > self.today():
            raise ValidationError("date_of_birth is in the future")
        signed = parse_date(consent_signed_on, "consent_signed_on")
        if signed and signed > self.today():
            raise ValidationError("consent_signed_on is in the future")
        if preferred_shape:
            validate_choice(preferred_shape, NAIL_SHAPES, "preferred_shape")
        if preferred_technician_id is not None:
            self._get_or_404("technicians", preferred_technician_id,
                             "technician")
        expires = ""
        if signed:
            expires = (signed + timedelta(
                days=self.setting_int("consent_valid_days"))).isoformat()
        values = {
            "name": require_text(name, "name", 200),
            "email": validate_email(email),
            "phone": optional_text(phone, "phone", 60),
            "date_of_birth": dob.isoformat() if dob else "",
            "allergies": validate_csv_choices(allergies, ALLERGENS,
                                              "allergies"),
            "medical_flags": validate_csv_choices(
                medical_flags, MEDICAL_FLAGS, "medical_flags"),
            "medical_clearance": self._bool(medical_clearance,
                                            "medical_clearance"),
            "guardian_name": optional_text(guardian_name, "guardian_name",
                                           200),
            "guardian_consent": self._bool(guardian_consent,
                                           "guardian_consent"),
            "consent_signed_on": signed.isoformat() if signed else "",
            "consent_expires_on": expires,
            "preferred_shape": preferred_shape or "",
            "preferred_colors": optional_text(preferred_colors,
                                              "preferred_colors", 500),
            "preferred_technician_id": preferred_technician_id,
            "notes": optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("clients", values)
        return self.store.get("clients", row_id)

    def update_client(self, client_id, **fields):
        client = self._get_or_404("clients", client_id, "client")
        allowed = {"name", "email", "phone", "date_of_birth", "allergies",
                   "medical_flags", "medical_clearance", "guardian_name",
                   "guardian_consent", "preferred_shape",
                   "preferred_colors", "preferred_technician_id", "notes",
                   "active"}
        self._reject_unknown(fields, allowed)
        values = {}
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 200)
        if "email" in fields:
            values["email"] = validate_email(fields["email"])
        if "phone" in fields:
            values["phone"] = optional_text(fields["phone"], "phone", 60)
        if "date_of_birth" in fields:
            dob = parse_date(fields["date_of_birth"], "date_of_birth")
            if dob and dob > self.today():
                raise ValidationError("date_of_birth is in the future")
            values["date_of_birth"] = dob.isoformat() if dob else ""
        if "allergies" in fields:
            values["allergies"] = validate_csv_choices(
                fields["allergies"], ALLERGENS, "allergies")
        if "medical_flags" in fields:
            values["medical_flags"] = validate_csv_choices(
                fields["medical_flags"], MEDICAL_FLAGS, "medical_flags")
        for flag in ("medical_clearance", "guardian_consent", "active"):
            if flag in fields:
                values[flag] = self._bool(fields[flag], flag)
        if "guardian_name" in fields:
            values["guardian_name"] = optional_text(
                fields["guardian_name"], "guardian_name", 200)
        if "preferred_shape" in fields:
            shape = fields["preferred_shape"] or ""
            if shape:
                validate_choice(shape, NAIL_SHAPES, "preferred_shape")
            values["preferred_shape"] = shape
        if "preferred_colors" in fields:
            values["preferred_colors"] = optional_text(
                fields["preferred_colors"], "preferred_colors", 500)
        if "preferred_technician_id" in fields:
            tech_id = fields["preferred_technician_id"]
            if tech_id is not None:
                self._get_or_404("technicians", tech_id, "technician")
            values["preferred_technician_id"] = tech_id
        if "notes" in fields:
            values["notes"] = optional_text(fields["notes"], "notes")
        if not values:
            return client
        return self._apply_update("clients", client_id, values)

    def sign_consent(self, client_id, signed_on=None):
        self._get_or_404("clients", client_id, "client")
        signed = parse_date(signed_on, "signed_on") or self.today()
        if signed > self.today():
            raise ValidationError("signed_on is in the future")
        expires = signed + timedelta(
            days=self.setting_int("consent_valid_days"))
        return self._apply_update("clients", client_id, {
            "consent_signed_on": signed.isoformat(),
            "consent_expires_on": expires.isoformat()})

    def client_age(self, client, on=None):
        dob = parse_date(client.get("date_of_birth"), "date_of_birth")
        if not dob:
            return None
        return age_on(dob, on or self.today())

    def consent_valid(self, client, on=None):
        on = on or self.today()
        expires = parse_date(client.get("consent_expires_on"),
                             "consent_expires_on")
        return bool(client.get("consent_signed_on") and expires
                    and on <= expires)

    def check_client_eligible(self, client, service, on=None):
        """Raise ValidationError if the client may not receive service."""
        on = on or self.today()
        kind = service["kind"]
        if not client["active"]:
            raise ValidationError(f"client {client['id']} is inactive")
        if kind == "consultation":
            return True
        flags = set(split_csv(client["medical_flags"]))
        refused = flags & REFUSAL_FLAGS
        if refused:
            raise ValidationError(
                "service refused: client has "
                + ", ".join(sorted(refused))
                + " (refer to a clinician; do not treat)")
        if kind == "pedicure":
            caution = flags & PEDICURE_CAUTION_FLAGS
            if caution and not client["medical_clearance"]:
                raise ValidationError(
                    "pedicure requires recorded medical clearance for: "
                    + ", ".join(sorted(caution)))
        # Kind-inherent chemicals always gate, even if a legacy or
        # restored service row lists fewer of them.
        chemicals = (set(split_csv(service["chemicals"]))
                     | set(split_csv(KIND_CHEMICALS.get(kind, ""))))
        allergies = set(split_csv(client["allergies"]))
        clash = chemicals & allergies
        if clash:
            raise ValidationError(
                "allergy gate: service uses "
                + ", ".join(sorted(clash))
                + " and the client is allergic")
        if kind in CHEMICAL_KINDS or kind in ENHANCEMENT_KINDS:
            age = self.client_age(client, on)
            if age is None:
                raise ValidationError(
                    "date_of_birth is required before chemical/enhancement "
                    "services (minor policy cannot be verified)")
            floor = self.setting_int("chemical_min_age")
            if age < floor:
                raise ValidationError(
                    f"chemical services are not offered under age {floor}")
            minor_age = self.setting_int("minor_enhancement_age")
            if kind in ENHANCEMENT_KINDS and age < minor_age:
                if not (client["guardian_consent"]
                        and client["guardian_name"]):
                    raise ValidationError(
                        f"under-{minor_age} acrylic/gel work requires "
                        "recorded guardian consent and guardian name")
        if service["requires_consent"] and not self.consent_valid(client, on):
            raise ValidationError(
                "a signed, unexpired consent form is required")
        return True

    # ---------- technicians ----------
    def add_technician(self, name, email="", phone="", skills="",
                       hourly_rate_cents=0, commission_bps=0,
                       license_expires_on="", hygiene_cert_expires_on="",
                       availability=None, days_off="", notes=""):
        values = {
            "name": require_text(name, "name", 200),
            "email": validate_email(email),
            "phone": optional_text(phone, "phone", 60),
            "skills": validate_csv_choices(skills, TECHNICIAN_SKILLS,
                                           "skills"),
            "hourly_rate_cents": require_cents(hourly_rate_cents,
                                               "hourly_rate_cents"),
            "commission_bps": require_int(commission_bps, "commission_bps",
                                          0, 10000),
            "license_expires_on": self._date_field(license_expires_on,
                                                   "license_expires_on"),
            "hygiene_cert_expires_on": self._date_field(
                hygiene_cert_expires_on, "hygiene_cert_expires_on"),
            "availability": json.dumps(validate_availability(availability)),
            "days_off": validate_days_off(days_off),
            "notes": optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("technicians", values)
        return self.store.get("technicians", row_id)

    def update_technician(self, technician_id, **fields):
        tech = self._get_or_404("technicians", technician_id, "technician")
        allowed = {"name", "email", "phone", "skills", "hourly_rate_cents",
                   "commission_bps", "license_expires_on",
                   "hygiene_cert_expires_on", "availability", "days_off",
                   "notes", "active"}
        self._reject_unknown(fields, allowed)
        values = {}
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 200)
        if "email" in fields:
            values["email"] = validate_email(fields["email"])
        if "phone" in fields:
            values["phone"] = optional_text(fields["phone"], "phone", 60)
        if "skills" in fields:
            values["skills"] = validate_csv_choices(
                fields["skills"], TECHNICIAN_SKILLS, "skills")
        if "hourly_rate_cents" in fields:
            values["hourly_rate_cents"] = require_cents(
                fields["hourly_rate_cents"], "hourly_rate_cents")
        if "commission_bps" in fields:
            values["commission_bps"] = require_int(
                fields["commission_bps"], "commission_bps", 0, 10000)
        for field in ("license_expires_on", "hygiene_cert_expires_on"):
            if field in fields:
                values[field] = self._date_field(fields[field], field)
        if "availability" in fields:
            values["availability"] = json.dumps(
                validate_availability(fields["availability"]))
        if "days_off" in fields:
            values["days_off"] = validate_days_off(fields["days_off"])
        if "notes" in fields:
            values["notes"] = optional_text(fields["notes"], "notes")
        if "active" in fields:
            values["active"] = self._bool(fields["active"], "active")
        if not values:
            return tech
        return self._apply_update("technicians", technician_id, values)

    def technician_certification_status(self, technician, on=None):
        on = on or self.today()
        status = {}
        for key, field in (("license", "license_expires_on"),
                           ("hygiene", "hygiene_cert_expires_on")):
            expires = parse_date(technician.get(field), field)
            status[key + "_expires_on"] = technician.get(field, "")
            status[key + "_valid"] = bool(expires and on <= expires)
        status["valid"] = status["license_valid"] and status["hygiene_valid"]
        return status

    def check_technician_eligible(self, technician, service, starts_at,
                                  ends_at, cert_on=None):
        if not technician["active"]:
            raise ValidationError(
                f"technician {technician['id']} is inactive")
        # Kind-inherent skill always gates (see check_client_eligible).
        required = (service["required_skill"]
                    or KIND_SKILL.get(service["kind"], ""))
        if required and required not in split_csv(technician["skills"]):
            raise ValidationError(
                f"technician lacks required skill: {required}")
        if service["kind"] != "consultation":
            # Booking checks certification on the appointment date;
            # completion passes today, so a license that expired
            # between the appointment and a late completion blocks.
            status = self.technician_certification_status(
                technician, cert_on or starts_at.date())
            if not status["valid"]:
                missing = [k for k in ("license", "hygiene")
                           if not status[k + "_valid"]]
                raise ValidationError(
                    "technician certification expired/missing: "
                    + ", ".join(missing))
        if starts_at.date().isoformat() in split_csv(technician["days_off"]):
            raise ValidationError("technician is off on that day")
        availability = json.loads(technician["availability"] or "{}")
        if not within_availability(availability, starts_at, ends_at):
            raise ValidationError(
                "appointment is outside technician working hours")
        return True

    # ---------- stations ----------
    def add_station(self, name, station_type="manicure-table",
                    sterilization_required=True, lamp_bulb_hours=0,
                    lamp_bulb_max_hours=None, bulb_installed_on="",
                    maintenance_due_on="", filter_due_on="", notes=""):
        validate_choice(station_type, STATION_TYPES, "station_type")
        if lamp_bulb_max_hours is None:
            lamp_bulb_max_hours = (self.setting_int("lamp_bulb_max_hours")
                                   if station_type in
                                   ("manicure-table", "uv-lamp") else 0)
        values = {
            "name": require_text(name, "name", 200),
            "station_type": station_type,
            "sterilization_required": self._bool(sterilization_required,
                                                 "sterilization_required"),
            "lamp_bulb_hours": require_int(lamp_bulb_hours,
                                           "lamp_bulb_hours", 0, 1000000),
            "lamp_bulb_max_hours": require_int(lamp_bulb_max_hours,
                                               "lamp_bulb_max_hours",
                                               0, 1000000),
            "bulb_installed_on": self._date_field(bulb_installed_on,
                                                  "bulb_installed_on"),
            "maintenance_due_on": self._date_field(maintenance_due_on,
                                                   "maintenance_due_on"),
            "filter_due_on": self._date_field(filter_due_on,
                                              "filter_due_on"),
            "notes": optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        try:
            with self.store.transaction():
                row_id = self.store.insert("stations", values)
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError("station name already exists") from None
            raise
        return self.store.get("stations", row_id)

    def update_station(self, station_id, **fields):
        station = self._get_or_404("stations", station_id, "station")
        allowed = {"name", "station_type", "sterilization_required",
                   "lamp_bulb_hours", "lamp_bulb_max_hours",
                   "bulb_installed_on", "maintenance_due_on",
                   "filter_due_on", "notes", "active"}
        self._reject_unknown(fields, allowed)
        values = {}
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 200)
        if "station_type" in fields:
            values["station_type"] = validate_choice(
                fields["station_type"], STATION_TYPES, "station_type")
        for flag in ("sterilization_required", "active"):
            if flag in fields:
                values[flag] = self._bool(fields[flag], flag)
        for field in ("lamp_bulb_hours", "lamp_bulb_max_hours"):
            if field in fields:
                values[field] = require_int(fields[field], field, 0, 1000000)
        for field in ("bulb_installed_on", "maintenance_due_on",
                      "filter_due_on"):
            if field in fields:
                values[field] = self._date_field(fields[field], field)
        if "notes" in fields:
            values["notes"] = optional_text(fields["notes"], "notes")
        if not values:
            return station
        return self._apply_update("stations", station_id, values,
                                  unique_label="station name")

    def log_sterilization(self, station_id, method="autoclave",
                          result="pass", performed_on=None, cycle_id="",
                          operator="", notes=""):
        self._get_or_404("stations", station_id, "station")
        validate_choice(method, STERILIZATION_METHODS, "method")
        validate_choice(result, ("pass", "fail"), "result")
        performed = parse_date(performed_on, "performed_on") or self.today()
        if performed > self.today():
            raise ValidationError("performed_on is in the future")
        with self.store.transaction():
            row_id = self.store.insert("sterilization_logs", {
                "station_id": station_id,
                "performed_on": performed.isoformat(), "method": method,
                "result": result,
                "cycle_id": optional_text(cycle_id, "cycle_id", 120),
                "operator": optional_text(operator, "operator", 200),
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self.store.get("sterilization_logs", row_id)

    def station_compliance(self, station, on=None):
        on = on or self.today()
        logs = self.store.all(
            "sterilization_logs", "station_id=?", (station["id"],),
            order="performed_on, id")
        autoclave = [r for r in logs if r["method"] == "autoclave"]
        latest = autoclave[-1] if autoclave else None
        valid_days = self.setting_int("sterilization_valid_days")
        sterilization_ok = bool(
            latest and latest["result"] == "pass"
            and parse_date(latest["performed_on"])
            + timedelta(days=valid_days - 1) >= on
            and parse_date(latest["performed_on"]) <= on)
        lamp_max = station["lamp_bulb_max_hours"]
        lamp_ok = not (lamp_max and station["lamp_bulb_hours"] >= lamp_max)
        maintenance_due = parse_date(station["maintenance_due_on"],
                                     "maintenance_due_on")
        filter_due = parse_date(station["filter_due_on"], "filter_due_on")
        maintenance_ok = not (maintenance_due and maintenance_due < on)
        filter_ok = not (filter_due and filter_due < on)
        problems = []
        if station["sterilization_required"] and not sterilization_ok:
            problems.append("sterilization overdue or failed")
        if not lamp_ok:
            problems.append("lamp bulb hours exhausted")
        if not maintenance_ok:
            problems.append("maintenance overdue")
        if not filter_ok:
            problems.append("ventilation filter overdue")
        return {
            "station_id": station["id"], "on": on.isoformat(),
            "sterilization_ok": sterilization_ok,
            "latest_autoclave_on": latest["performed_on"] if latest else "",
            "latest_autoclave_result": latest["result"] if latest else "",
            "lamp_ok": lamp_ok,
            "lamp_bulb_hours": station["lamp_bulb_hours"],
            "lamp_bulb_max_hours": lamp_max,
            "maintenance_ok": maintenance_ok, "filter_ok": filter_ok,
            "usable": not problems, "problems": problems,
        }

    def check_station_usable(self, station, service, on=None,
                             sterilization_on=None):
        # Sterilization is checked as of today at booking time (a
        # future autoclave log cannot exist yet); maintenance, filter
        # and lamp state are checked as of the appointment date.
        # Completion re-checks everything on the day.
        on = on or self.today()
        if not station["active"]:
            raise ValidationError(f"station {station['id']} is inactive")
        required = (service["station_type"]
                    or KIND_STATION.get(service["kind"], ""))
        if required and station["station_type"] != required:
            raise ValidationError(
                f"service needs a {required} station, not "
                f"{station['station_type']}")
        compliance = self.station_compliance(station, on)
        problems = list(compliance["problems"])
        if sterilization_on is not None and sterilization_on != on:
            today_status = self.station_compliance(
                station, sterilization_on)
            problems = [p for p in problems
                        if p != "sterilization overdue or failed"]
            if station["sterilization_required"] and not \
                    today_status["sterilization_ok"]:
                problems.append("sterilization overdue or failed")
        # Lamp exhaustion only blocks lamp-cured work; a plain manicure
        # at the same table may proceed.
        if service["kind"] not in LAMP_KINDS:
            problems = [p for p in problems
                        if p != "lamp bulb hours exhausted"]
        if problems:
            raise ValidationError(
                f"station {station['name']} blocked: "
                + "; ".join(problems))
        return True

    def log_maintenance(self, station_id, kind="general", performed_on=None,
                        next_due_on="", operator="", notes=""):
        station = self._get_or_404("stations", station_id, "station")
        validate_choice(kind, MAINTENANCE_KINDS, "kind")
        performed = parse_date(performed_on, "performed_on") or self.today()
        if performed > self.today():
            raise ValidationError("performed_on is in the future")
        next_due = parse_date(next_due_on, "next_due_on")
        if kind == "ventilation-filter" and not next_due:
            next_due = performed + timedelta(
                days=self.setting_int("filter_interval_days"))
        with self.store.transaction():
            row_id = self.store.insert("maintenance_logs", {
                "station_id": station_id, "kind": kind,
                "performed_on": performed.isoformat(),
                "next_due_on": next_due.isoformat() if next_due else "",
                "operator": optional_text(operator, "operator", 200),
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
            updates = {}
            if kind == "lamp-bulb":
                updates["lamp_bulb_hours"] = 0
                updates["bulb_installed_on"] = performed.isoformat()
            if kind == "ventilation-filter" and next_due:
                updates["filter_due_on"] = next_due.isoformat()
            if kind in ("general", "pedicure-jet", "table-cleaning"):
                updates["maintenance_due_on"] = (
                    next_due.isoformat() if next_due else "")
            if updates:
                self.store.update("stations", station_id, updates)
        return self.store.get("maintenance_logs", row_id)

    def record_lamp_hours(self, station_id, hours):
        station = self._get_or_404("stations", station_id, "station")
        require_int(hours, "hours", 1, 10000)
        return self._apply_update("stations", station_id, {
            "lamp_bulb_hours": station["lamp_bulb_hours"] + hours})

    # ---------- services catalog ----------
    def add_service(self, name, kind, duration_minutes=60, buffer_minutes=0,
                    price_cents=0, deposit_percent=None,
                    deposit_required=True, requires_consent=True,
                    required_skill=None, station_type=None, chemicals=None,
                    fill_cycle_weeks=0, notes=""):
        validate_choice(kind, SERVICE_KINDS, "kind")
        if deposit_percent is not None:
            require_int(deposit_percent, "deposit_percent", 0, 100)
        if required_skill is None:
            required_skill = KIND_SKILL[kind]
        elif required_skill:
            validate_choice(required_skill, TECHNICIAN_SKILLS,
                            "required_skill")
        if station_type is None:
            station_type = KIND_STATION[kind]
        elif station_type:
            validate_choice(station_type, STATION_TYPES, "station_type")
        if chemicals is None:
            chemicals = KIND_CHEMICALS[kind]
        chemicals = validate_csv_choices(chemicals, ALLERGENS, "chemicals")
        self._validate_service_gates(kind, chemicals, required_skill,
                                     station_type)
        if kind == "fill-in" and not fill_cycle_weeks:
            fill_cycle_weeks = self.setting_int("fill_cycle_weeks")
        values = {
            "name": require_text(name, "name", 200), "kind": kind,
            "duration_minutes": require_int(duration_minutes,
                                            "duration_minutes", 5, 12 * 60),
            "buffer_minutes": require_int(buffer_minutes, "buffer_minutes",
                                          0, 240),
            "price_cents": require_cents(price_cents, "price_cents"),
            "deposit_percent": deposit_percent,
            "deposit_required": self._bool(deposit_required,
                                           "deposit_required"),
            "requires_consent": self._bool(requires_consent,
                                           "requires_consent"),
            "required_skill": required_skill or "",
            "station_type": station_type or "",
            "chemicals": chemicals,
            "fill_cycle_weeks": require_int(fill_cycle_weeks,
                                            "fill_cycle_weeks", 0, 8),
            "notes": optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        try:
            with self.store.transaction():
                row_id = self.store.insert("services", values)
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError("service name already exists") from None
            raise
        return self.store.get("services", row_id)

    def update_service(self, service_id, **fields):
        service = self._get_or_404("services", service_id, "service")
        allowed = {"name", "kind", "duration_minutes", "buffer_minutes",
                   "price_cents", "deposit_percent", "deposit_required",
                   "requires_consent", "required_skill", "station_type",
                   "chemicals", "fill_cycle_weeks", "notes", "active"}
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
        if "buffer_minutes" in fields:
            values["buffer_minutes"] = require_int(
                fields["buffer_minutes"], "buffer_minutes", 0, 240)
        if "price_cents" in fields:
            values["price_cents"] = require_cents(fields["price_cents"],
                                                  "price_cents")
        if "deposit_percent" in fields:
            pct = fields["deposit_percent"]
            values["deposit_percent"] = (
                None if pct is None else require_int(
                    pct, "deposit_percent", 0, 100))
        for flag in ("deposit_required", "requires_consent", "active"):
            if flag in fields:
                values[flag] = self._bool(fields[flag], flag)
        if "required_skill" in fields:
            skill = fields["required_skill"] or ""
            if skill:
                validate_choice(skill, TECHNICIAN_SKILLS, "required_skill")
            values["required_skill"] = skill
        if "station_type" in fields:
            stype = fields["station_type"] or ""
            if stype:
                validate_choice(stype, STATION_TYPES, "station_type")
            values["station_type"] = stype
        if "chemicals" in fields:
            values["chemicals"] = validate_csv_choices(
                fields["chemicals"], ALLERGENS, "chemicals")
        if "fill_cycle_weeks" in fields:
            values["fill_cycle_weeks"] = require_int(
                fields["fill_cycle_weeks"], "fill_cycle_weeks", 0, 8)
        if "notes" in fields:
            values["notes"] = optional_text(fields["notes"], "notes")
        if not values:
            return service
        # Changing kind recomputes kind-derived gates unless the same
        # call explicitly overrides them; the merged row must never
        # blank or weaken the allergy/skill/station gates.
        effective_kind = values.get("kind", service["kind"])
        if effective_kind != service["kind"]:
            if "chemicals" not in values:
                values["chemicals"] = KIND_CHEMICALS[effective_kind]
            if "required_skill" not in values:
                values["required_skill"] = KIND_SKILL[effective_kind]
            if "station_type" not in values:
                values["station_type"] = KIND_STATION[effective_kind]
            if effective_kind == "fill-in" and \
                    "fill_cycle_weeks" not in values and \
                    not service["fill_cycle_weeks"]:
                values["fill_cycle_weeks"] = self.setting_int(
                    "fill_cycle_weeks")
        self._validate_service_gates(
            effective_kind,
            values.get("chemicals", service["chemicals"]),
            values.get("required_skill", service["required_skill"]),
            values.get("station_type", service["station_type"]))
        return self._apply_update("services", service_id, values,
                                  unique_label="service name")

    def deposit_due_cents(self, service):
        if not service["deposit_required"]:
            return 0
        percent = service["deposit_percent"]
        if percent is None:
            percent = self.setting_int("default_deposit_percent")
        return percent_of(service["price_cents"], percent)

    @staticmethod
    def _effective_station_type(service):
        return (service["station_type"]
                or KIND_STATION.get(service["kind"], ""))

    @staticmethod
    def _validate_service_gates(kind, chemicals, required_skill,
                                station_type):
        """Refuse catalog rows that would disable safety gates.

        Chemicals may be extended but never reduced below the
        kind-inherent set; skill and station may be customized but
        never blanked for kinds that inherently need them.
        """
        inherent = set(split_csv(KIND_CHEMICALS[kind]))
        missing = inherent - set(split_csv(chemicals))
        if missing:
            raise ValidationError(
                f"{kind} services must declare chemicals "
                f"{', '.join(sorted(inherent))} (allergy gate); "
                f"missing: {', '.join(sorted(missing))}")
        if KIND_SKILL[kind] and not required_skill:
            raise ValidationError(
                f"{kind} services must declare a required_skill "
                "(skill gate cannot be blanked)")
        if KIND_STATION[kind] and not station_type:
            raise ValidationError(
                f"{kind} services must declare a station_type "
                "(station gate cannot be blanked)")

    # ---------- scheduling ----------
    def _conflicts(self, starts, ends, client_id, technician_id,
                   station_id, exclude_id=None):
        rows = self.store.all(
            "appointments", "status IN ('scheduled','completed')")
        for row in rows:
            if exclude_id and row["id"] == exclude_id:
                continue
            other_start = parse_datetime(row["starts_at"])
            other_end = parse_datetime(row["ends_at"])
            if not overlaps(starts, ends, other_start, other_end):
                continue
            if row["technician_id"] == technician_id:
                raise ConflictError(
                    f"technician already booked (appointment {row['id']})")
            if station_id and row["station_id"] == station_id:
                raise ConflictError(
                    f"station already booked (appointment {row['id']})")
            if row["client_id"] == client_id:
                raise ConflictError(
                    f"client already booked (appointment {row['id']})")

    def book_appointment(self, *args, **kwargs):
        with self.store.transaction():
            return self._book_appointment_impl(*args, **kwargs)

    def _book_appointment_impl(self, client_id, technician_id, service_id,
                               starts_at, station_id=None,
                               membership_id=None, notes="",
                               recurrence_group=""):
        client = self._get_or_404("clients", client_id, "client")
        technician = self._get_or_404("technicians", technician_id,
                                      "technician")
        service = self._get_or_404("services", service_id, "service")
        if not service["active"]:
            raise ValidationError(f"service {service_id} is inactive")
        starts = parse_datetime(starts_at, "starts_at")
        if starts < self.now():
            raise ValidationError("cannot book in the past")
        ends = starts + timedelta(minutes=service["duration_minutes"]
                                  + service["buffer_minutes"])
        self.check_client_eligible(client, service, starts.date())
        self.check_technician_eligible(technician, service, starts, ends)
        station = None
        if self._effective_station_type(service):
            if station_id is None:
                raise ValidationError(
                    "service needs a "
                    f"{self._effective_station_type(service)} station")
            station = self._get_or_404("stations", station_id, "station")
            self.check_station_usable(station, service, starts.date(),
                                      sterilization_on=self.today())
        elif station_id is not None:
            station = self._get_or_404("stations", station_id, "station")
            self.check_station_usable(station, service, starts.date(),
                                      sterilization_on=self.today())
        membership = None
        if membership_id is not None:
            membership = self._get_or_404("memberships", membership_id,
                                          "membership")
            self._check_membership_usable(membership, client, service,
                                          starts.date())
        self._conflicts(starts, ends, client_id, technician_id,
                        station["id"] if station else None)
        values = {
            "client_id": client_id, "technician_id": technician_id,
            "station_id": station["id"] if station else None,
            "service_id": service_id, "membership_id": membership_id,
            "membership_redeemed": 0,
            "recurrence_group": optional_text(recurrence_group,
                                              "recurrence_group", 80),
            "starts_at": starts.strftime("%Y-%m-%d %H:%M"),
            "ends_at": ends.strftime("%Y-%m-%d %H:%M"),
            "duration_minutes": service["duration_minutes"],
            "status": "scheduled",
            "deposit_required_cents": self.deposit_due_cents(service),
            "deposit_paid_cents": 0, "forfeited_cents": 0,
            "single_use_confirmed": 0, "chemical_lots": "",
            "cancelled_at": "", "completed_at": "",
            "notes": optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("appointments", values)
        return self.store.get("appointments", row_id)

    def book_recurring(self, client_id, technician_id, service_id,
                       starts_at, station_id=None, occurrences=4,
                       interval_weeks=None, membership_id=None, notes=""):
        """Book a fill-in series atomically: all occurrences or none."""
        require_int(occurrences, "occurrences", 1, 52)
        service = self._get_or_404("services", service_id, "service")
        if interval_weeks is None:
            interval_weeks = (service["fill_cycle_weeks"]
                              or self.setting_int("fill_cycle_weeks"))
        require_int(interval_weeks, "interval_weeks", 1, 8)
        first = parse_datetime(starts_at, "starts_at")
        group = "rec-" + secrets.token_hex(6)
        booked = []
        with self.store.transaction():
            for index in range(occurrences):
                when = first + timedelta(weeks=interval_weeks * index)
                booked.append(self._book_appointment_impl(
                    client_id, technician_id, service_id, when,
                    station_id=station_id, membership_id=membership_id,
                    notes=notes, recurrence_group=group))
        return booked

    def pay_deposit(self, *args, **kwargs):
        with self.store.transaction():
            return self._pay_deposit_impl(*args, **kwargs)

    def _pay_deposit_impl(self, appointment_id, amount_cents, method="card",
                          gift_card_code=""):
        appt = self._get_or_404("appointments", appointment_id,
                                "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("deposits apply to scheduled appointments")
        require_cents(amount_cents, "amount_cents", minimum=1)
        validate_choice(method, EXTERNAL_PAYMENT_METHODS, "method")
        due = appt["deposit_required_cents"] - appt["deposit_paid_cents"]
        if due <= 0:
            raise ValidationError("deposit already fully paid")
        if amount_cents > due:
            raise ValidationError(
                f"deposit overpayment: only {due} cents due")
        gift_card = None
        if method == "gift-card":
            gift_card = self._debit_gift_card(gift_card_code, amount_cents)
        with self.store.transaction():
            self.store.insert("deposit_ledger", {
                "appointment_id": appointment_id,
                "client_id": appt["client_id"],
                "amount_cents": amount_cents, "kind": "paid",
                "notes": method, "created_at": self._stamp()})
            self.store.insert("payments", {
                "invoice_id": None, "client_id": appt["client_id"],
                "gift_card_id": gift_card["id"] if gift_card else None,
                "appointment_id": appointment_id, "membership_id": None,
                "amount_cents": amount_cents, "method": method,
                "kind": "deposit", "paid_on": self.today().isoformat(),
                "notes": "", "refund_of_payment_id": None,
                "created_at": self._stamp()})
            self.store.update("appointments", appointment_id, {
                "deposit_paid_cents":
                    appt["deposit_paid_cents"] + amount_cents})
        return self.store.get("appointments", appointment_id)

    def _deposit_balance(self, appointment_id):
        return sum(r["amount_cents"] for r in self.store.all(
            "deposit_ledger", "appointment_id=?", (appointment_id,)))

    def _refund_deposit_tenders(self, appt, refunded, notes):
        """Refund a deposit to its original tenders, oldest first.

        Gift-card portions re-credit the card (no cash leaves the
        till); cash/card portions are recorded as negative payments
        of the same method. Each refund row links to the deposit
        payment it reverses so refundable balances stay exact.
        """
        remaining = refunded
        deposit_payments = [p for p in self.store.all(
            "payments", "appointment_id=? AND kind='deposit'",
            (appt["id"],)) if p["amount_cents"] > 0]
        for payment in deposit_payments:
            if remaining <= 0:
                break
            portion = min(remaining, self._refundable_cents(payment))
            if portion <= 0:
                continue
            self.store.insert("payments", {
                "invoice_id": None, "client_id": appt["client_id"],
                "gift_card_id": payment["gift_card_id"],
                "appointment_id": appt["id"], "membership_id": None,
                "amount_cents": -portion, "method": payment["method"],
                "kind": "deposit-refund",
                "paid_on": self.today().isoformat(),
                "notes": notes,
                "refund_of_payment_id": payment["id"],
                "created_at": self._stamp()})
            if payment["method"] == "gift-card" \
                    and payment["gift_card_id"]:
                self._credit_gift_card(payment["gift_card_id"], portion)
            remaining -= portion
        if remaining > 0:
            # Legacy/restored ledger balance with no payment rows:
            # record the remainder as a plain cash-side refund.
            self.store.insert("payments", {
                "invoice_id": None, "client_id": appt["client_id"],
                "gift_card_id": None,
                "appointment_id": appt["id"], "membership_id": None,
                "amount_cents": -remaining, "method": "other",
                "kind": "deposit-refund",
                "paid_on": self.today().isoformat(),
                "notes": notes, "refund_of_payment_id": None,
                "created_at": self._stamp()})

    def cancel_appointment(self, *args, **kwargs):
        with self.store.transaction():
            return self._cancel_appointment_impl(*args, **kwargs)

    def _cancel_appointment_impl(self, appointment_id, cancelled_at=None,
                                 reason=""):
        appt = self._get_or_404("appointments", appointment_id,
                                "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("only scheduled appointments cancel")
        when = (parse_datetime(cancelled_at, "cancelled_at")
                if cancelled_at else self.now())
        # A backdated timestamp must not convert a late cancel into
        # an early one: allow a short recording delay, clamp the rest
        # (and any future time) to now.
        earliest = self.now() - timedelta(minutes=60)
        when = min(max(when, earliest), self.now())
        starts = parse_datetime(appt["starts_at"])
        window = timedelta(hours=self.setting_int("cancel_window_hours"))
        late = starts - when < window
        balance = self._deposit_balance(appointment_id)
        forfeited = (percent_of(balance,
                                self.setting_int(
                                    "late_cancel_forfeit_percent"))
                     if late and balance > 0 else 0)
        refunded = balance - forfeited
        with self.store.transaction():
            if forfeited:
                self.store.insert("deposit_ledger", {
                    "appointment_id": appointment_id,
                    "client_id": appt["client_id"],
                    "amount_cents": -forfeited, "kind": "forfeited",
                    "notes": optional_text(reason, "reason", 500),
                    "created_at": self._stamp()})
            if refunded:
                self.store.insert("deposit_ledger", {
                    "appointment_id": appointment_id,
                    "client_id": appt["client_id"],
                    "amount_cents": -refunded, "kind": "refunded",
                    "notes": optional_text(reason, "reason", 500),
                    "created_at": self._stamp()})
                self._refund_deposit_tenders(
                    appt, refunded, "deposit refunded on cancellation")
            if appt["membership_redeemed"] and appt["membership_id"]:
                self._restore_membership_credit(appt)
            self.store.update("appointments", appointment_id, {
                "status": "cancelled",
                "cancelled_at": when.strftime("%Y-%m-%d %H:%M"),
                "forfeited_cents": forfeited,
                "membership_redeemed": 0,
                "notes": (appt["notes"] + " " + reason).strip()})
        result = self.store.get("appointments", appointment_id)
        result["late_cancel"] = late
        result["refunded_cents"] = refunded
        return result

    def mark_no_show(self, *args, **kwargs):
        with self.store.transaction():
            return self._mark_no_show_impl(*args, **kwargs)

    def _mark_no_show_impl(self, appointment_id):
        appt = self._get_or_404("appointments", appointment_id,
                                "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("only scheduled appointments no-show")
        if parse_datetime(appt["starts_at"]) > self.now():
            raise ValidationError("appointment has not started yet")
        balance = self._deposit_balance(appointment_id)
        forfeited = (percent_of(balance,
                                self.setting_int(
                                    "no_show_forfeit_percent"))
                     if balance > 0 else 0)
        refunded = balance - forfeited
        with self.store.transaction():
            if forfeited:
                self.store.insert("deposit_ledger", {
                    "appointment_id": appointment_id,
                    "client_id": appt["client_id"],
                    "amount_cents": -forfeited, "kind": "forfeited",
                    "notes": "no-show", "created_at": self._stamp()})
            if refunded:
                self.store.insert("deposit_ledger", {
                    "appointment_id": appointment_id,
                    "client_id": appt["client_id"],
                    "amount_cents": -refunded, "kind": "refunded",
                    "notes": "no-show remainder",
                    "created_at": self._stamp()})
                self._refund_deposit_tenders(
                    appt, refunded,
                    "deposit remainder refunded after no-show")
            # A redeemed membership credit is NOT restored on no-show:
            # the slot was held and the visit is consumed.
            self.store.update("appointments", appointment_id, {
                "status": "no-show", "forfeited_cents": forfeited})
        return self.store.get("appointments", appointment_id)

    def reschedule_appointment(self, *args, **kwargs):
        with self.store.transaction():
            return self._reschedule_appointment_impl(*args, **kwargs)

    def _reschedule_appointment_impl(self, appointment_id, new_starts_at,
                                     station_id=None):
        appt = self._get_or_404("appointments", appointment_id,
                                "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("only scheduled appointments reschedule")
        client = self._get_or_404("clients", appt["client_id"], "client")
        technician = self._get_or_404("technicians",
                                      appt["technician_id"], "technician")
        service = self._get_or_404("services", appt["service_id"],
                                   "service")
        starts = parse_datetime(new_starts_at, "new_starts_at")
        if starts < self.now():
            raise ValidationError("cannot reschedule into the past")
        ends = starts + timedelta(minutes=service["duration_minutes"]
                                  + service["buffer_minutes"])
        self.check_client_eligible(client, service, starts.date())
        self.check_technician_eligible(technician, service, starts, ends)
        new_station_id = station_id if station_id is not None \
            else appt["station_id"]
        if self._effective_station_type(service) \
                and new_station_id is None:
            raise ValidationError(
                "service needs a "
                f"{self._effective_station_type(service)} station")
        if new_station_id is not None:
            station = self._get_or_404("stations", new_station_id,
                                       "station")
            self.check_station_usable(station, service, starts.date(),
                                      sterilization_on=self.today())
        if appt["membership_id"]:
            # The pack must still cover the visit on the new date:
            # expiry, freeze and kind are re-checked here, not at the
            # door. An already-redeemed credit needs no new credit.
            membership = self._get_or_404("memberships",
                                          appt["membership_id"],
                                          "membership")
            self._check_membership_usable(
                membership, client, service, starts.date(),
                exclude_appointment_id=appointment_id,
                require_credit=not appt["membership_redeemed"])
        self._conflicts(starts, ends, appt["client_id"],
                        appt["technician_id"], new_station_id,
                        exclude_id=appointment_id)
        with self.store.transaction():
            self.store.update("appointments", appointment_id, {
                "starts_at": starts.strftime("%Y-%m-%d %H:%M"),
                "ends_at": ends.strftime("%Y-%m-%d %H:%M"),
                "station_id": new_station_id,
                "duration_minutes": service["duration_minutes"],
                "deposit_required_cents": self.deposit_due_cents(service)})
        return self.store.get("appointments", appointment_id)

    def complete_appointment(self, *args, **kwargs):
        with self.store.transaction():
            return self._complete_appointment_impl(*args, **kwargs)

    def _complete_appointment_impl(self, appointment_id,
                                   single_use_confirmed=False,
                                   chemical_lots="",
                                   consume_product_ids=None, notes=""):
        appt = self._get_or_404("appointments", appointment_id,
                                "appointment")
        if appt["status"] != "scheduled":
            raise ValidationError("only scheduled appointments complete")
        starts = parse_datetime(appt["starts_at"])
        if starts - timedelta(minutes=60) > self.now():
            raise ValidationError(
                "cannot complete before the appointment starts "
                "(60-minute early-arrival grace)")
        client = self._get_or_404("clients", appt["client_id"], "client")
        technician = self._get_or_404("technicians",
                                      appt["technician_id"], "technician")
        service = self._get_or_404("services", appt["service_id"],
                                   "service")
        ends = parse_datetime(appt["ends_at"])
        self.check_client_eligible(client, service, self.today())
        self.check_technician_eligible(technician, service, starts, ends,
                                       cert_on=self.today())
        station = None
        if appt["station_id"]:
            station = self._get_or_404("stations", appt["station_id"],
                                       "station")
            self.check_station_usable(station, service, self.today())
        if appt["deposit_paid_cents"] < appt["deposit_required_cents"]:
            raise ValidationError(
                "deposit must be paid in full before work starts")
        if service["kind"] != "consultation" and not single_use_confirmed:
            raise ValidationError(
                "single-use items (file/buffer) must be confirmed fresh "
                "for this client before completion")
        products = []
        for product_id in (consume_product_ids or []):
            product = self._get_or_404("products", product_id, "product")
            if not product["active"]:
                raise ValidationError(f"product {product_id} is inactive")
            expires = parse_date(product["expires_on"], "expires_on")
            if expires and expires < self.today():
                raise ValidationError(
                    f"product {product['sku']} expired on "
                    f"{product['expires_on']}; do not use")
            if product["stock_qty"] < 1:
                raise ConflictError(
                    f"product {product['sku']} is out of stock")
            products.append(product)
        with self.store.transaction():
            if appt["membership_id"] and not appt["membership_redeemed"]:
                # Debit exactly once: redeem-then-complete must not
                # double-debit, so the flag guards this path.
                self._debit_membership_credit(appt)
            for product in products:
                self._adjust_stock(product["id"], -1, "appointment-use",
                                   ref=f"appointment:{appointment_id}")
            if station is not None and service["kind"] in LAMP_KINDS \
                    and station["lamp_bulb_max_hours"]:
                # Lamp-cured work ages the bulb automatically:
                # ceil(duration/60) hours per completed visit, so the
                # exhaustion gate cannot be bypassed by never logging
                # hours manually. Manual logging still adds on top.
                bulb_hours = -(-service["duration_minutes"] // 60)
                self.store.update("stations", station["id"], {
                    "lamp_bulb_hours":
                        station["lamp_bulb_hours"] + bulb_hours})
            self.store.update("appointments", appointment_id, {
                "status": "completed",
                "completed_at": self._stamp(),
                "single_use_confirmed":
                    1 if single_use_confirmed else 0,
                "chemical_lots": optional_text(chemical_lots,
                                               "chemical_lots", 500),
                "notes": (appt["notes"] + " " + notes).strip()})
        return self.store.get("appointments", appointment_id)

    # ---------- waitlist ----------
    def add_waitlist(self, client_id, service_id, desired_on,
                     technician_id=None, window_start="", window_end="",
                     notes=""):
        self._get_or_404("clients", client_id, "client")
        self._get_or_404("services", service_id, "service")
        if technician_id is not None:
            self._get_or_404("technicians", technician_id, "technician")
        desired = parse_date(desired_on, "desired_on", required=True)
        if desired < self.today():
            raise ValidationError("desired_on is in the past")
        for label, value in (("window_start", window_start),
                             ("window_end", window_end)):
            if value and not __import__("re").match(
                    r"^([01]\d|2[0-3]):[0-5]\d$", value):
                raise ValidationError(f"{label} must be HH:MM")
        if window_start and window_end and window_start >= window_end:
            raise ValidationError("window_start must precede window_end")
        with self.store.transaction():
            row_id = self.store.insert("waitlist", {
                "client_id": client_id, "service_id": service_id,
                "technician_id": technician_id,
                "desired_on": desired.isoformat(),
                "window_start": window_start, "window_end": window_end,
                "status": "waiting", "appointment_id": None,
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self.store.get("waitlist", row_id)

    def set_waitlist_status(self, waitlist_id, status):
        entry = self._get_or_404("waitlist", waitlist_id, "waitlist entry")
        validate_choice(status, ("offered", "expired", "cancelled"),
                        "status")
        if entry["status"] not in ("waiting", "offered"):
            raise ValidationError(
                f"waitlist entry is {entry['status']}, cannot change")
        return self._apply_update("waitlist", waitlist_id,
                                  {"status": status})

    def book_from_waitlist(self, waitlist_id, technician_id, starts_at,
                           station_id=None, override=False):
        """Book a waitlist entry, honoring the queue by default.

        Without ``override=True`` the booking must match the entry's
        desired date and time window and technician preference, and
        no earlier waiting/offered entry for the same service and
        date may be skipped. Override is the operator's explicit,
        auditable queue-jump (e.g. the head entry declined by phone
        but was not yet marked expired).
        """
        with self.store.transaction():
            entry = self._get_or_404("waitlist", waitlist_id,
                                     "waitlist entry")
            if entry["status"] not in ("waiting", "offered"):
                raise ValidationError(
                    f"waitlist entry is {entry['status']}, cannot book")
            starts = parse_datetime(starts_at, "starts_at")
            if not override:
                if starts.date().isoformat() != entry["desired_on"]:
                    raise ValidationError(
                        "waitlist entry wants "
                        f"{entry['desired_on']}, not "
                        f"{starts.date().isoformat()} "
                        "(pass override=True to book anyway)")
                start_time = starts.strftime("%H:%M")
                if entry["window_start"] and \
                        start_time < entry["window_start"]:
                    raise ValidationError(
                        "start is before the waitlist window "
                        f"{entry['window_start']}-{entry['window_end']} "
                        "(pass override=True to book anyway)")
                if entry["window_end"] and \
                        start_time >= entry["window_end"]:
                    raise ValidationError(
                        "start is at/after the waitlist window end "
                        f"{entry['window_start']}-{entry['window_end']} "
                        "(pass override=True to book anyway)")
                if entry["technician_id"] is not None and \
                        entry["technician_id"] != technician_id:
                    raise ValidationError(
                        "waitlist entry prefers technician "
                        f"{entry['technician_id']} "
                        "(pass override=True to book anyway)")
                ahead = [other for other in self.store.all(
                    "waitlist",
                    "service_id=? AND desired_on=? AND id<? "
                    "AND status IN ('waiting','offered')",
                    (entry["service_id"], entry["desired_on"],
                     entry["id"]))]
                if ahead:
                    raise ConflictError(
                        f"waitlist entry {ahead[0]['id']} is ahead in "
                        "the queue for this service and date "
                        "(offer/expire it first, or pass override=True)")
            appt = self._book_appointment_impl(
                entry["client_id"], technician_id, entry["service_id"],
                starts_at, station_id=station_id)
            self.store.update("waitlist", waitlist_id, {
                "status": "booked", "appointment_id": appt["id"]})
            return appt

    def list_waitlist(self, status=""):
        if status:
            return self.store.all("waitlist", "status=?", (status,))
        return self.store.all("waitlist")

    # ---------- memberships / prepaid packs ----------
    def _check_membership_usable(self, membership, client, service, on,
                                 exclude_appointment_id=None,
                                 require_credit=True):
        if membership["client_id"] != client["id"]:
            raise ValidationError("membership belongs to another client")
        if membership["status"] == "frozen":
            frozen_until = parse_date(membership["frozen_until"],
                                      "frozen_until")
            if frozen_until and on <= frozen_until:
                raise ValidationError("membership is frozen")
            raise ValidationError("membership is frozen (unfreeze first)")
        if membership["status"] != "active":
            # An exhausted pack whose last credit is already redeemed
            # for this very visit may still be rescheduled.
            if not (membership["status"] == "exhausted"
                    and not require_credit):
                raise ValidationError(
                    f"membership is {membership['status']}, not active")
        if require_credit:
            # Credits already promised to scheduled (not yet
            # redeemed) visits are reserved: a 1-credit pack cannot
            # back a 4-visit recurring series or a second booking.
            reserved = 0
            for other in self.store.all(
                    "appointments",
                    "membership_id=? AND status='scheduled' "
                    "AND membership_redeemed=0", (membership["id"],)):
                if other["id"] != exclude_appointment_id:
                    reserved += 1
            if membership["remaining_credits"] - reserved < 1:
                raise ValidationError(
                    "membership has no unreserved credits left "
                    f"({membership['remaining_credits']} remaining, "
                    f"{reserved} already booked)")
        expires = parse_date(membership["expires_on"], "expires_on")
        if expires and on > expires:
            raise ValidationError("membership has expired")
        starts = parse_date(membership["starts_on"], "starts_on")
        if starts and on < starts:
            raise ValidationError("membership has not started yet")
        if (membership["service_kind"]
                and membership["service_kind"] != service["kind"]):
            raise ValidationError(
                f"membership covers {membership['service_kind']}, "
                f"not {service['kind']}")
        return True

    def create_membership(self, client_id, name, total_credits,
                          price_cents=0, service_kind="", starts_on=None,
                          expires_on="", valid_days=None, notes=""):
        self._get_or_404("clients", client_id, "client")
        require_int(total_credits, "total_credits", 1, 1000)
        require_cents(price_cents, "price_cents")
        if service_kind:
            validate_choice(service_kind, SERVICE_KINDS, "service_kind")
        starts = parse_date(starts_on, "starts_on") or self.today()
        expires = parse_date(expires_on, "expires_on")
        if not expires:
            days = valid_days if valid_days is not None else \
                self.setting_int("membership_valid_days")
            require_int(days, "valid_days", 1, 3650)
            expires = starts + timedelta(days=days)
        if expires < starts:
            raise ValidationError("expires_on precedes starts_on")
        credit_value = (price_cents // total_credits) if total_credits else 0
        with self.store.transaction():
            row_id = self.store.insert("memberships", {
                "client_id": client_id,
                "name": require_text(name, "name", 200),
                "total_credits": total_credits,
                "remaining_credits": total_credits,
                "price_cents": price_cents,
                "credit_value_cents": credit_value,
                "service_kind": service_kind, "status": "active",
                "starts_on": starts.isoformat(),
                "expires_on": expires.isoformat(), "frozen_until": "",
                "frozen_since": "",
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
            self.store.insert("membership_ledger", {
                "membership_id": row_id, "appointment_id": None,
                "delta": total_credits, "kind": "purchase",
                "notes": "", "created_at": self._stamp()})
        return self.store.get("memberships", row_id)

    def purchase_membership(self, client_id, name, total_credits,
                            price_cents, method="card", gift_card_code="",
                            **kwargs):
        """Create a pack and collect payment via an invoice, atomically."""
        require_cents(price_cents, "price_cents")
        validate_choice(method, EXTERNAL_PAYMENT_METHODS, "method")
        with self.store.transaction():
            membership = self.create_membership(
                client_id, name, total_credits, price_cents=price_cents,
                **kwargs)
            invoice = self._create_invoice_impl(
                client_id,
                [{"description": f"Membership: {name}", "qty": 1,
                  "unit_price_cents": price_cents}],
                membership_id=membership["id"],
                notes="prepaid visit pack")
            # The invoice total includes VAT; collect exactly that.
            if invoice["total_cents"]:
                self._record_payment_impl(
                    invoice["id"], invoice["total_cents"], method=method,
                    gift_card_code=gift_card_code,
                    kind="membership-purchase")
            membership = self.store.get("memberships", membership["id"])
            membership["invoice_id"] = invoice["id"]
            return membership

    def freeze_membership(self, membership_id, frozen_until):
        membership = self._get_or_404("memberships", membership_id,
                                      "membership")
        if membership["status"] != "active":
            raise ValidationError("only active memberships freeze")
        until = parse_date(frozen_until, "frozen_until", required=True)
        if until < self.today():
            raise ValidationError("frozen_until is in the past")
        return self._apply_update("memberships", membership_id, {
            "status": "frozen", "frozen_until": until.isoformat(),
            "frozen_since": self.today().isoformat()})

    def unfreeze_membership(self, membership_id, extend_expiry=True):
        membership = self._get_or_404("memberships", membership_id,
                                      "membership")
        if membership["status"] != "frozen":
            raise ValidationError("membership is not frozen")
        values = {"status": "active", "frozen_until": "",
                  "frozen_since": ""}
        if extend_expiry:
            # Extend only by days actually spent frozen (freeze
            # start to today), never by the unused remainder of the
            # planned freeze window: same-day freeze/unfreeze cycles
            # extend expiry by zero.
            frozen_since = parse_date(membership.get("frozen_since"),
                                      "frozen_since")
            expires = parse_date(membership["expires_on"], "expires_on")
            if frozen_since and expires:
                extra = max(0, (self.today() - frozen_since).days)
                values["expires_on"] = (
                    expires + timedelta(days=extra)).isoformat()
        return self._apply_update("memberships", membership_id, values)

    def expire_memberships(self, on=None):
        on = on or self.today()
        expired = 0
        with self.store.transaction():
            for membership in self.store.all(
                    "memberships", "status IN ('active','frozen')"):
                expires = parse_date(membership["expires_on"], "expires_on")
                if expires and on > expires:
                    self.store.update("memberships", membership["id"],
                                      {"status": "expired"})
                    expired += 1
        return {"expired": expired}

    def _debit_membership_credit(self, appt):
        membership = self._get_or_404("memberships", appt["membership_id"],
                                      "membership")
        client = self._get_or_404("clients", appt["client_id"], "client")
        service = self._get_or_404("services", appt["service_id"],
                                   "service")
        self._check_membership_usable(
            membership, client, service, self.today(),
            exclude_appointment_id=appt["id"])
        remaining = membership["remaining_credits"] - 1
        self.store.insert("membership_ledger", {
            "membership_id": membership["id"],
            "appointment_id": appt["id"], "delta": -1, "kind": "redeem",
            "notes": "", "created_at": self._stamp()})
        self.store.update("memberships", membership["id"], {
            "remaining_credits": remaining,
            "status": "exhausted" if remaining == 0 else "active"})
        self.store.update("appointments", appt["id"],
                          {"membership_redeemed": 1})

    def _restore_membership_credit(self, appt):
        membership = self.store.get("memberships", appt["membership_id"])
        if not membership:
            return
        remaining = min(membership["total_credits"],
                        membership["remaining_credits"] + 1)
        status = membership["status"]
        if status == "exhausted":
            status = "active"
        self.store.insert("membership_ledger", {
            "membership_id": membership["id"],
            "appointment_id": appt["id"], "delta": 1, "kind": "restore",
            "notes": "appointment cancelled",
            "created_at": self._stamp()})
        self.store.update("memberships", membership["id"], {
            "remaining_credits": remaining, "status": status})

    def redeem_membership(self, membership_id, appointment_id):
        """Debit one credit for an appointment, exactly once."""
        with self.store.transaction():
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["status"] not in ("scheduled", "completed"):
                raise ValidationError(
                    "credits redeem against scheduled/completed visits")
            if appt["membership_redeemed"]:
                if appt["membership_id"] == membership_id:
                    return appt  # idempotent: already debited once
                raise ConflictError(
                    "appointment already redeemed another membership")
            membership = self._get_or_404("memberships", membership_id,
                                          "membership")
            self.store.update("appointments", appointment_id,
                              {"membership_id": membership_id})
            appt = self.store.get("appointments", appointment_id)
            self._debit_membership_credit(appt)
            return self.store.get("appointments", appointment_id)

    @staticmethod
    def _membership_credit_value(membership):
        """Value of the credit being applied for this visit.

        Per-credit value floors (price // credits); the final credit
        carries the division remainder so no cent is stranded:
        a 10000-cent / 3-credit pack applies 3333, 3333, then 3334.
        ``membership`` must reflect the state AFTER the debit, so
        remaining_credits == 0 marks the final credit.
        """
        value = membership["credit_value_cents"]
        if membership["remaining_credits"] == 0 \
                and membership["total_credits"] > 0:
            value = (membership["price_cents"]
                     - value * (membership["total_credits"] - 1))
        return max(0, value)

    def _cancel_membership_pack(self, membership, notes):
        """Cancel a pack and zero its credits via the ledger."""
        if membership["status"] == "cancelled":
            return
        if membership["remaining_credits"]:
            self.store.insert("membership_ledger", {
                "membership_id": membership["id"],
                "appointment_id": None,
                "delta": -membership["remaining_credits"],
                "kind": "cancelled", "notes": notes,
                "created_at": self._stamp()})
        self.store.update("memberships", membership["id"], {
            "status": "cancelled", "remaining_credits": 0,
            "frozen_until": "", "frozen_since": ""})

    def membership_ledger(self, membership_id):
        self._get_or_404("memberships", membership_id, "membership")
        return self.store.all("membership_ledger", "membership_id=?",
                              (membership_id,))

    def list_memberships(self, client_id=None):
        if client_id is not None:
            return self.store.all("memberships", "client_id=?",
                                  (client_id,))
        return self.store.all("memberships")

    # ---------- inventory ----------
    def add_product(self, sku, name, category="other", brand="", color="",
                    lot="", expires_on="", single_use=False, price_cents=0,
                    cost_cents=0, stock_qty=0, low_stock_threshold=0):
        validate_choice(category, PRODUCT_CATEGORIES, "category")
        if category == "single-use":
            single_use = True
        values = {
            "sku": require_text(sku, "sku", 80),
            "name": require_text(name, "name", 200), "category": category,
            "brand": optional_text(brand, "brand", 120),
            "color": optional_text(color, "color", 120),
            "lot": optional_text(lot, "lot", 120),
            "expires_on": self._date_field(expires_on, "expires_on"),
            "single_use": self._bool(single_use, "single_use"),
            "price_cents": require_cents(price_cents, "price_cents"),
            "cost_cents": require_cents(cost_cents, "cost_cents"),
            "stock_qty": require_int(stock_qty, "stock_qty", 0, 1000000),
            "low_stock_threshold": require_int(low_stock_threshold,
                                               "low_stock_threshold",
                                               0, 1000000),
            "active": 1, "created_at": self._stamp(),
        }
        try:
            with self.store.transaction():
                row_id = self.store.insert("products", values)
                if values["stock_qty"]:
                    self.store.insert("stock_movements", {
                        "product_id": row_id, "delta": values["stock_qty"],
                        "reason": "initial", "ref": "",
                        "created_at": self._stamp()})
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError("product SKU already exists") from None
            raise
        return self.store.get("products", row_id)

    def update_product(self, product_id, **fields):
        product = self._get_or_404("products", product_id, "product")
        allowed = {"sku", "name", "category", "brand", "color", "lot",
                   "expires_on", "single_use", "price_cents", "cost_cents",
                   "low_stock_threshold", "active"}
        self._reject_unknown(fields, allowed)
        values = {}
        if "sku" in fields:
            values["sku"] = require_text(fields["sku"], "sku", 80)
        if "name" in fields:
            values["name"] = require_text(fields["name"], "name", 200)
        if "category" in fields:
            values["category"] = validate_choice(
                fields["category"], PRODUCT_CATEGORIES, "category")
        for field in ("brand", "color", "lot"):
            if field in fields:
                values[field] = optional_text(fields[field], field, 120)
        if "expires_on" in fields:
            values["expires_on"] = self._date_field(fields["expires_on"],
                                                    "expires_on")
        for flag in ("single_use", "active"):
            if flag in fields:
                values[flag] = self._bool(fields[flag], flag)
        for field in ("price_cents", "cost_cents"):
            if field in fields:
                values[field] = require_cents(fields[field], field)
        if "low_stock_threshold" in fields:
            values["low_stock_threshold"] = require_int(
                fields["low_stock_threshold"], "low_stock_threshold",
                0, 1000000)
        if not values:
            return product
        return self._apply_update("products", product_id, values,
                                  unique_label="product SKU")

    def _adjust_stock(self, product_id, delta, reason, ref=""):
        product = self._get_or_404("products", product_id, "product")
        new_qty = product["stock_qty"] + delta
        if new_qty < 0:
            raise ConflictError(
                f"stock for {product['sku']} cannot go below zero")
        self.store.update("products", product_id, {"stock_qty": new_qty})
        self.store.insert("stock_movements", {
            "product_id": product_id, "delta": delta,
            "reason": optional_text(reason, "reason", 200),
            "ref": optional_text(ref, "ref", 200),
            "created_at": self._stamp()})
        return self.store.get("products", product_id)

    def adjust_stock(self, product_id, delta, reason="adjustment"):
        require_int(delta, "delta", -1000000, 1000000)
        if delta == 0:
            raise ValidationError("delta must not be zero")
        with self.store.transaction():
            return self._adjust_stock(product_id, delta, reason)

    def low_stock(self):
        return [p for p in self.store.all("products", "active=1")
                if p["stock_qty"] <= p["low_stock_threshold"]]

    def expired_products(self, on=None):
        on = on or self.today()
        return [p for p in self.store.all("products", "active=1")
                if p["expires_on"]
                and parse_date(p["expires_on"]) < on]

    def expiring_products(self, within_days=30, on=None):
        on = on or self.today()
        require_int(within_days, "within_days", 0, 3650)
        horizon = on + timedelta(days=within_days)
        return [p for p in self.store.all("products", "active=1")
                if p["expires_on"]
                and on <= parse_date(p["expires_on"]) <= horizon]

    # ---------- gift cards ----------
    def create_gift_card(self, code, amount_cents, expires_on="",
                         method="cash", record_sale=True):
        require_cents(amount_cents, "amount_cents", minimum=1)
        validate_choice(method, ("cash", "card", "transfer", "other"),
                        "method")
        expires = parse_date(expires_on, "expires_on")
        if not expires and self.setting_int("gift_card_valid_days"):
            expires = self.today() + timedelta(
                days=self.setting_int("gift_card_valid_days"))
        if expires and expires < self.today():
            raise ValidationError("expires_on is in the past")
        try:
            with self.store.transaction():
                row_id = self.store.insert("gift_cards", {
                    "code": require_text(code, "code", 80),
                    "initial_cents": amount_cents,
                    "balance_cents": amount_cents, "status": "active",
                    "expires_on": expires.isoformat() if expires else "",
                    "created_at": self._stamp()})
                if record_sale:
                    self.store.insert("payments", {
                        "invoice_id": None, "client_id": None,
                        "gift_card_id": row_id, "appointment_id": None,
                        "membership_id": None,
                        "amount_cents": amount_cents, "method": method,
                        "kind": "gift-card-sale",
                        "paid_on": self.today().isoformat(), "notes": "",
                        "refund_of_payment_id": None,
                        "created_at": self._stamp()})
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError("gift card code already exists") from None
            raise
        return self.store.get("gift_cards", row_id)

    def gift_card_by_code(self, code):
        rows = self.store.all("gift_cards", "code=?",
                              (require_text(code, "code", 80),))
        if not rows:
            raise NotFoundError("gift card not found")
        return rows[0]

    def _debit_gift_card(self, code, amount_cents):
        card = self.gift_card_by_code(code)
        if card["status"] != "active":
            raise ValidationError(f"gift card is {card['status']}")
        expires = parse_date(card["expires_on"], "expires_on")
        if expires and self.today() > expires:
            raise ValidationError("gift card has expired")
        if card["balance_cents"] < amount_cents:
            raise ValidationError(
                f"gift card balance {card['balance_cents']} cents is "
                f"below {amount_cents} cents")
        balance = card["balance_cents"] - amount_cents
        self.store.update("gift_cards", card["id"], {
            "balance_cents": balance,
            "status": "exhausted" if balance == 0 else "active"})
        return self.store.get("gift_cards", card["id"])

    def _credit_gift_card(self, gift_card_id, amount_cents):
        card = self.store.get("gift_cards", gift_card_id)
        if not card:
            return
        balance = min(card["initial_cents"],
                      card["balance_cents"] + amount_cents)
        self.store.update("gift_cards", gift_card_id, {
            "balance_cents": balance,
            "status": "active" if balance else card["status"]})

    # ---------- invoices & payments ----------
    def create_invoice(self, *args, **kwargs):
        with self.store.transaction():
            return self._create_invoice_impl(*args, **kwargs)

    def _create_invoice_impl(self, client_id, lines, appointment_id=None,
                             membership_id=None, apply_deposit=False,
                             apply_membership=False, vat_bps=None,
                             issued_on=None, due_on=None, notes="",
                             extras_only=False, _stock_reason="invoice-sale"):
        client = self._get_or_404("clients", client_id, "client")
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError("invoice needs at least one line")
        if extras_only and (apply_deposit or apply_membership
                            or membership_id is not None):
            raise ValidationError(
                "an extras-only invoice cannot apply a deposit or "
                "membership credit (those belong to the visit invoice)")
        appt = None
        if appointment_id is not None:
            appt = self._get_or_404("appointments", appointment_id,
                                    "appointment")
            if appt["client_id"] != client_id:
                raise ValidationError(
                    "appointment belongs to another client")
            # One live invoice per visit: a second full invoice would
            # double-charge the client and double-pay commission,
            # and could re-apply a membership credit whose first
            # application happened to be zero. Extras (e.g. a retail
            # product added later) need the explicit extras_only
            # flag; voiding the first invoice frees the visit.
            if not extras_only:
                live = self.store.all(
                    "invoices",
                    "appointment_id=? AND status!='void' "
                    "AND extras_only=0",
                    (appointment_id,))
                if live:
                    raise ConflictError(
                        f"appointment {appointment_id} already has "
                        f"invoice {live[0]['id']}; void it first or "
                        "pass extras_only=True for an extras invoice")
        cleaned = []
        subtotal = 0
        product_qty = {}
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError("invoice lines must be objects")
            description = require_text(line.get("description", ""),
                                       "description", 300)
            qty = require_int(line.get("qty", 1), "qty", 1, 100000)
            unit = require_cents(line.get("unit_price_cents", 0),
                                 "unit_price_cents")
            product_id = line.get("product_id")
            technician_id = line.get("technician_id")
            if product_id is not None:
                product = self._get_or_404("products", product_id,
                                           "product")
                if not product["active"]:
                    raise ValidationError(
                        f"product {product['sku']} is inactive; "
                        "cannot invoice it")
                expires = parse_date(product["expires_on"], "expires_on")
                if expires and expires < self.today():
                    raise ValidationError(
                        f"product {product['sku']} is expired; "
                        "cannot invoice it")
                product_qty[product_id] = \
                    product_qty.get(product_id, 0) + qty
                if product_qty[product_id] > product["stock_qty"]:
                    raise ConflictError(
                        f"only {product['stock_qty']} of "
                        f"{product['sku']} in stock")
            if technician_id is not None:
                self._get_or_404("technicians", technician_id, "technician")
            line_total = qty * unit
            subtotal += line_total
            cleaned.append((description, qty, unit, line_total,
                            product_id, technician_id))
        if vat_bps is None:
            vat_bps = self.setting_int("vat_bps")
        require_int(vat_bps, "vat_bps", 0, 10000)
        vat = vat_on(subtotal, vat_bps)
        total = subtotal + vat
        issued = parse_date(issued_on, "issued_on") or self.today()
        # Bound invoice dates so revenue/commission cannot be shifted
        # into a future (or ancient) period at will.
        if issued > self.today():
            raise ValidationError("issued_on is in the future")
        if issued < self.today() - timedelta(days=366):
            raise ValidationError(
                "issued_on is more than a year in the past")
        due = parse_date(due_on, "due_on") or issued + timedelta(
            days=self.setting_int("invoice_due_days"))
        if due < issued:
            raise ValidationError("due_on precedes issued_on")
        if due > issued + timedelta(days=366):
            raise ValidationError(
                "due_on is more than a year after issued_on")
        deposit_applied = 0
        if apply_deposit:
            if not appt:
                raise ValidationError(
                    "apply_deposit needs an appointment")
            if appt["status"] != "completed":
                raise ValidationError(
                    "deposits apply once the visit is completed")
            deposit_applied = min(self._deposit_balance(appointment_id),
                                  total)
            if deposit_applied <= 0:
                raise ValidationError("no deposit balance to apply")
        membership_applied = 0
        membership = None
        effective_membership_id = None if extras_only else (
            membership_id or (appt["membership_id"] if appt else None))
        want_membership = not extras_only and (apply_membership or bool(
            appt and appt["membership_redeemed"]
            and effective_membership_id))
        if want_membership:
            if not effective_membership_id:
                raise ValidationError("no membership to apply")
            if not appt:
                raise ValidationError(
                    "membership credit applies against an appointment")
            # Credit value may only be applied to a visit that
            # actually happened, from the very pack that was (or is
            # now) debited for that visit. Applying pre-completion
            # would let a later cancellation restore the credit
            # while the invoice stays paid; applying another pack's
            # value would spend it without a debit.
            if appt["status"] != "completed":
                raise ValidationError(
                    "membership credit applies once the visit is "
                    "completed")
            if membership_id is not None and appt["membership_id"] \
                    and membership_id != appt["membership_id"]:
                raise ValidationError(
                    "membership_id does not match the membership "
                    "attached to this appointment")
            membership = self._get_or_404("memberships",
                                          effective_membership_id,
                                          "membership")
            if membership["client_id"] != client_id:
                raise ValidationError(
                    "membership belongs to another client")
            if not appt["membership_redeemed"]:
                # Debit now, exactly once (flag guards completion path).
                if not appt["membership_id"]:
                    self.store.update("appointments", appt["id"],
                                      {"membership_id": membership["id"]})
                    appt = self.store.get("appointments", appt["id"])
                self._debit_membership_credit(appt)
                membership = self.store.get("memberships",
                                            membership["id"])
            remaining_after_deposit = total - deposit_applied
            membership_applied = min(
                self._membership_credit_value(membership),
                remaining_after_deposit)
        with self.store.transaction():
            invoice_id = self.store.insert("invoices", {
                "client_id": client_id, "appointment_id": appointment_id,
                "membership_id": effective_membership_id
                if want_membership else membership_id,
                "issued_on": issued.isoformat(), "due_on": due.isoformat(),
                "status": "issued", "subtotal_cents": subtotal,
                "vat_bps": vat_bps, "vat_cents": vat,
                "total_cents": total,
                "deposit_applied_cents": deposit_applied,
                "membership_applied_cents": membership_applied,
                "extras_only": 1 if extras_only else 0,
                "notes": optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for description, qty, unit, line_total, product_id, tech_id \
                    in cleaned:
                self.store.insert("invoice_lines", {
                    "invoice_id": invoice_id, "description": description,
                    "qty": qty, "unit_price_cents": unit,
                    "line_total_cents": line_total,
                    "product_id": product_id, "technician_id": tech_id})
            # Product lines take stock off the shelf in the same
            # transaction (availability/active/expiry checked above),
            # so voiding can restock exactly what was decremented.
            for product_id, qty in product_qty.items():
                self._adjust_stock(product_id, -qty, _stock_reason,
                                   ref=f"invoice:{invoice_id}")
            if deposit_applied:
                self.store.insert("deposit_ledger", {
                    "appointment_id": appointment_id,
                    "client_id": client_id,
                    "amount_cents": -deposit_applied, "kind": "applied",
                    "notes": f"invoice {invoice_id}",
                    "created_at": self._stamp()})
                self.store.insert("payments", {
                    "invoice_id": invoice_id, "client_id": client_id,
                    "gift_card_id": None,
                    "appointment_id": appointment_id,
                    "membership_id": None,
                    "amount_cents": deposit_applied, "method": "deposit",
                    "kind": "deposit-applied",
                    "paid_on": issued.isoformat(), "notes": "",
                    "refund_of_payment_id": None,
                    "created_at": self._stamp()})
            if membership_applied:
                self.store.insert("payments", {
                    "invoice_id": invoice_id, "client_id": client_id,
                    "gift_card_id": None,
                    "appointment_id": appointment_id,
                    "membership_id": membership["id"],
                    "amount_cents": membership_applied,
                    "method": "membership-credit",
                    "kind": "membership-credit",
                    "paid_on": issued.isoformat(), "notes": "",
                    "refund_of_payment_id": None,
                    "created_at": self._stamp()})
            self._refresh_invoice_status(invoice_id)
        return self.invoice_with_balance(invoice_id)

    def invoice_paid_cents(self, invoice_id):
        return sum(p["amount_cents"] for p in self.store.all(
            "payments", "invoice_id=?", (invoice_id,)))

    def _refresh_invoice_status(self, invoice_id):
        invoice = self.store.get("invoices", invoice_id)
        if not invoice or invoice["status"] == "void":
            return
        paid = self.invoice_paid_cents(invoice_id)
        if paid >= invoice["total_cents"]:
            status = "paid"
        elif paid > 0:
            status = "partial"
        else:
            status = "issued"
        self.store.update("invoices", invoice_id, {"status": status})

    def invoice_with_balance(self, invoice_id):
        invoice = self._get_or_404("invoices", invoice_id, "invoice")
        paid = self.invoice_paid_cents(invoice_id)
        invoice["paid_cents"] = paid
        invoice["balance_cents"] = invoice["total_cents"] - paid
        invoice["lines"] = self.store.all(
            "invoice_lines", "invoice_id=?", (invoice_id,))
        return invoice

    def record_payment(self, *args, **kwargs):
        with self.store.transaction():
            return self._record_payment_impl(*args, **kwargs)

    def _record_payment_impl(self, invoice_id, amount_cents, method="cash",
                             gift_card_code="", paid_on=None, notes="",
                             kind="payment"):
        invoice = self._get_or_404("invoices", invoice_id, "invoice")
        if invoice["status"] == "void":
            raise ValidationError("cannot pay a void invoice")
        require_cents(amount_cents, "amount_cents", minimum=1)
        validate_choice(method, EXTERNAL_PAYMENT_METHODS, "method")
        balance = invoice["total_cents"] - self.invoice_paid_cents(
            invoice_id)
        if balance <= 0:
            raise ValidationError("invoice is already fully paid")
        if amount_cents > balance:
            raise ValidationError(
                f"overpayment: only {balance} cents outstanding")
        paid = parse_date(paid_on, "paid_on") or self.today()
        if paid > self.today():
            raise ValidationError("paid_on is in the future")
        if paid < self.today() - timedelta(days=366):
            raise ValidationError(
                "paid_on is more than a year in the past")
        gift_card = None
        if method == "gift-card":
            gift_card = self._debit_gift_card(gift_card_code, amount_cents)
        with self.store.transaction():
            payment_id = self.store.insert("payments", {
                "invoice_id": invoice_id, "client_id": invoice["client_id"],
                "gift_card_id": gift_card["id"] if gift_card else None,
                "appointment_id": invoice["appointment_id"],
                "membership_id": invoice["membership_id"],
                "amount_cents": amount_cents, "method": method,
                "kind": kind, "paid_on": paid.isoformat(),
                "notes": optional_text(notes, "notes"),
                "refund_of_payment_id": None,
                "created_at": self._stamp()})
            self._refresh_invoice_status(invoice_id)
        return self.store.get("payments", payment_id)

    def _refundable_cents(self, payment):
        refunded = -sum(p["amount_cents"] for p in self.store.all(
            "payments", "refund_of_payment_id=?", (payment["id"],)))
        return payment["amount_cents"] - refunded

    def refund_payment(self, payment_id, amount_cents=None, reason=""):
        """Refund a payment, unwinding whatever it funded.

        Kind-aware: refunding a deposit debits the deposit ledger,
        refunding a gift-card sale cancels the (unused) card, and
        refunding a membership purchase cancels the (unused) pack —
        all in the same transaction, so funded value can never
        survive its own refund. Gift-card-funded payments refund
        back onto the card, never as cash.
        """
        with self.store.transaction():
            payment = self._get_or_404("payments", payment_id, "payment")
            if payment["amount_cents"] <= 0:
                raise ValidationError("only positive payments refund")
            if payment["method"] in ("membership-credit", "deposit"):
                raise ValidationError(
                    f"{payment['method']} payments are reversed by "
                    "voiding the invoice, not refunded as cash")
            refundable = self._refundable_cents(payment)
            if refundable <= 0:
                raise ValidationError("payment already fully refunded")
            amount = refundable if amount_cents is None else amount_cents
            require_cents(amount, "amount_cents", minimum=1)
            if amount > refundable:
                raise ValidationError(
                    f"only {refundable} cents remain refundable")
            kind = payment["kind"]
            if kind == "deposit":
                appt = self._get_or_404(
                    "appointments", payment["appointment_id"],
                    "appointment")
                if amount > self._deposit_balance(appt["id"]):
                    raise ValidationError(
                        "deposit balance is below the refund amount "
                        "(already applied, forfeited or refunded)")
                self.store.insert("deposit_ledger", {
                    "appointment_id": appt["id"],
                    "client_id": appt["client_id"],
                    "amount_cents": -amount, "kind": "refunded",
                    "notes": optional_text(reason, "reason", 500),
                    "created_at": self._stamp()})
                self.store.update("appointments", appt["id"], {
                    "deposit_paid_cents": max(
                        0, appt["deposit_paid_cents"] - amount)})
            elif kind == "gift-card-sale":
                card = self._get_or_404("gift_cards",
                                        payment["gift_card_id"],
                                        "gift card")
                if amount != refundable or \
                        refundable != payment["amount_cents"]:
                    raise ValidationError(
                        "a gift-card sale refunds in full or not at all")
                if card["balance_cents"] != card["initial_cents"] \
                        or card["status"] == "cancelled":
                    raise ValidationError(
                        "gift card has been used; its sale cannot be "
                        "refunded (refund the purchases instead)")
                self.store.update("gift_cards", card["id"], {
                    "balance_cents": 0, "status": "cancelled"})
            elif kind == "membership-purchase":
                membership = self._get_or_404(
                    "memberships", payment["membership_id"], "membership")
                if amount != refundable or \
                        refundable != payment["amount_cents"]:
                    raise ValidationError(
                        "a membership purchase refunds in full or "
                        "not at all")
                used = [r for r in self.store.all(
                    "membership_ledger", "membership_id=?",
                    (membership["id"],)) if r["kind"] == "redeem"]
                if used or membership["remaining_credits"] != \
                        membership["total_credits"]:
                    raise ValidationError(
                        "membership credits have been used; the "
                        "purchase cannot be refunded")
                self._cancel_membership_pack(
                    membership, "purchase refunded")
            refund_id = self.store.insert("payments", {
                "invoice_id": payment["invoice_id"],
                "client_id": payment["client_id"],
                "gift_card_id": payment["gift_card_id"],
                "appointment_id": payment["appointment_id"],
                "membership_id": payment["membership_id"],
                "amount_cents": -amount, "method": payment["method"],
                "kind": "refund", "paid_on": self.today().isoformat(),
                "notes": optional_text(reason, "reason", 500),
                "refund_of_payment_id": payment_id,
                "created_at": self._stamp()})
            if payment["method"] == "gift-card" \
                    and payment["gift_card_id"] \
                    and kind != "gift-card-sale":
                self._credit_gift_card(payment["gift_card_id"], amount)
            if payment["invoice_id"]:
                self._refresh_invoice_status(payment["invoice_id"])
            return self.store.get("payments", refund_id)

    def void_invoice(self, invoice_id, reason=""):
        with self.store.transaction():
            invoice = self._get_or_404("invoices", invoice_id, "invoice")
            if invoice["status"] == "void":
                raise ValidationError("invoice already void")
            payments = self.store.all("payments", "invoice_id=?",
                                      (invoice_id,))
            # Voiding a membership-purchase invoice cancels the pack
            # it funded; a partly-used pack cannot be voided into
            # free credits.
            for payment in payments:
                if payment["kind"] != "membership-purchase" \
                        or payment["amount_cents"] <= 0:
                    continue
                membership = self._get_or_404(
                    "memberships", payment["membership_id"],
                    "membership")
                if membership["status"] == "cancelled":
                    continue
                used = [r for r in self.store.all(
                    "membership_ledger", "membership_id=?",
                    (membership["id"],)) if r["kind"] == "redeem"]
                if used or membership["remaining_credits"] != \
                        membership["total_credits"]:
                    raise ValidationError(
                        "membership credits have been used; this "
                        "purchase invoice cannot be voided")
                self._cancel_membership_pack(
                    membership, f"invoice {invoice_id} voided")
            for payment in payments:
                if payment["amount_cents"] <= 0:
                    continue
                refundable = self._refundable_cents(payment)
                if refundable <= 0:
                    continue
                self.store.insert("payments", {
                    "invoice_id": invoice_id,
                    "client_id": payment["client_id"],
                    "gift_card_id": payment["gift_card_id"],
                    "appointment_id": payment["appointment_id"],
                    "membership_id": payment["membership_id"],
                    "amount_cents": -refundable,
                    "method": payment["method"], "kind": "void-reversal",
                    "paid_on": self.today().isoformat(),
                    "notes": optional_text(reason, "reason", 500),
                    "refund_of_payment_id": payment["id"],
                    "created_at": self._stamp()})
                if (payment["method"] == "gift-card"
                        and payment["gift_card_id"]):
                    self._credit_gift_card(payment["gift_card_id"],
                                           refundable)
                if payment["method"] == "deposit" \
                        and invoice["appointment_id"]:
                    self.store.insert("deposit_ledger", {
                        "appointment_id": invoice["appointment_id"],
                        "client_id": invoice["client_id"],
                        "amount_cents": refundable, "kind": "restored",
                        "notes": f"invoice {invoice_id} voided",
                        "created_at": self._stamp()})
            # Restock exactly what this invoice decremented, per the
            # stock ledger — never line quantities alone, so a legacy
            # invoice whose product lines never touched stock cannot
            # create inventory by being voided.
            restock = {}
            for movement in self.store.all(
                    "stock_movements", "ref=?",
                    (f"invoice:{invoice_id}",)):
                if movement["delta"] < 0 and movement["reason"] in (
                        "invoice-sale", "retail-sale"):
                    restock[movement["product_id"]] = (
                        restock.get(movement["product_id"], 0)
                        - movement["delta"])
            for product_id, qty in restock.items():
                self._adjust_stock(product_id, qty, "void-restock",
                                   ref=f"invoice:{invoice_id}")
            self.store.update("invoices", invoice_id, {
                "status": "void",
                "notes": (invoice["notes"] + " VOID: " + reason).strip()})
            return self.invoice_with_balance(invoice_id)

    def sell_product(self, client_id, product_id, qty=1, method="cash",
                     gift_card_code="", technician_id=None):
        """Atomic retail sale: invoice + payment + stock decrement."""
        with self.store.transaction():
            product = self._get_or_404("products", product_id, "product")
            if not product["active"]:
                raise ValidationError("product is inactive")
            require_int(qty, "qty", 1, 100000)
            expires = parse_date(product["expires_on"], "expires_on")
            if expires and expires < self.today():
                raise ValidationError(
                    f"product {product['sku']} expired on "
                    f"{product['expires_on']}; do not sell")
            if product["stock_qty"] < qty:
                raise ConflictError(
                    f"only {product['stock_qty']} of {product['sku']} "
                    "in stock")
            # Stock decrement happens inside invoice creation.
            invoice = self._create_invoice_impl(client_id, [{
                "description": product["name"], "qty": qty,
                "unit_price_cents": product["price_cents"],
                "product_id": product_id,
                "technician_id": technician_id}],
                _stock_reason="retail-sale")
            if invoice["total_cents"]:
                self._record_payment_impl(
                    invoice["id"], invoice["total_cents"], method=method,
                    gift_card_code=gift_card_code, kind="retail")
            return self.invoice_with_balance(invoice["id"])

    def invoice_for_appointment(self, appointment_id, apply_deposit=True,
                                extra_lines=None, extras_only=False):
        appt = self._get_or_404("appointments", appointment_id,
                                "appointment")
        if appt["status"] != "completed":
            raise ValidationError(
                "invoice after completion (visit must be completed)")
        if extras_only:
            # Extras invoice for a visit that already has its visit
            # invoice: extra lines only, no service line, no deposit
            # or membership application.
            if not extra_lines:
                raise ValidationError(
                    "extras_only invoice needs extra_lines")
            return self.create_invoice(
                appt["client_id"], list(extra_lines),
                appointment_id=appointment_id, extras_only=True)
        service = self._get_or_404("services", appt["service_id"],
                                   "service")
        lines = [{"description": service["name"], "qty": 1,
                  "unit_price_cents": service["price_cents"],
                  "technician_id": appt["technician_id"]}]
        lines.extend(extra_lines or [])
        return self.create_invoice(
            appt["client_id"], lines, appointment_id=appointment_id,
            apply_deposit=apply_deposit
            and self._deposit_balance(appointment_id) > 0)

    # ---------- incidents ----------
    def log_incident(self, client_id, description, severity="minor",
                     appointment_id=None, occurred_on=None,
                     action_taken=""):
        self._get_or_404("clients", client_id, "client")
        if appointment_id is not None:
            self._get_or_404("appointments", appointment_id, "appointment")
        validate_choice(severity, ("minor", "moderate", "severe"),
                        "severity")
        occurred = parse_date(occurred_on, "occurred_on") or self.today()
        if occurred > self.today():
            raise ValidationError("occurred_on is in the future")
        with self.store.transaction():
            row_id = self.store.insert("incidents", {
                "client_id": client_id, "appointment_id": appointment_id,
                "occurred_on": occurred.isoformat(), "severity": severity,
                "description": require_text(description, "description",
                                            2000),
                "action_taken": optional_text(action_taken, "action_taken"),
                "resolved": 0, "created_at": self._stamp()})
        return self.store.get("incidents", row_id)

    def resolve_incident(self, incident_id):
        incident = self._get_or_404("incidents", incident_id, "incident")
        if incident["resolved"]:
            raise ValidationError("incident already resolved")
        return self._apply_update("incidents", incident_id,
                                  {"resolved": 1})

    # ---------- lists ----------
    def list_clients(self):
        return self.store.all("clients")

    def list_technicians(self):
        return self.store.all("technicians")

    def list_stations(self):
        return self.store.all("stations")

    def list_services(self):
        return self.store.all("services")

    def list_products(self):
        return self.store.all("products")

    def list_appointments(self, status=""):
        if status:
            return self.store.all("appointments", "status=?", (status,),
                                  order="starts_at, id")
        return self.store.all("appointments", order="starts_at, id")

    def list_invoices(self):
        return self.store.all("invoices")

    def list_gift_cards(self):
        return self.store.all("gift_cards")

    def list_incidents(self, unresolved_only=False):
        if unresolved_only:
            return self.store.all("incidents", "resolved=0")
        return self.store.all("incidents")
