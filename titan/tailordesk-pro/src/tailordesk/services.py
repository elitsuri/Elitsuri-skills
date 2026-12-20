"""Business rules for TailorDesk Pro.

Every mutation runs inside a BEGIN IMMEDIATE transaction and every
conflict/state check runs inside that transaction, so concurrent
CLI/dashboard use cannot smuggle in a double-booked fitting, a
reused garment tag, negative stock, or an unpaid pickup.
Money is integer cents; measurements integer millimetres;
inventory quantities integer milli-units.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class TailorService:
    def __init__(self, db_path="tailordesk.db", clock=None):
        self.store = Store(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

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
        return self.now().astimezone(self._tz()).date()

    def _timestamp(self, value, field="timestamp"):
        return d.parse_timestamp(value, field, tz=self._tz())

    def _stamp(self):
        return self.now().isoformat()

    # -- settings ---------------------------------------------------
    def settings(self):
        return {k: v for k, v in self.store.settings().items()
                if k not in d.INTERNAL_SETTING_KEYS}

    def _internal(self, key):
        return self.store.settings().get(
            key, d.DEFAULT_SETTINGS.get(key, ""))

    def _retired(self, key):
        try:
            values = json.loads(self._internal(key) or "[]")
        except ValueError:
            values = []
        return set(values) if isinstance(values, list) else set()

    def _retire(self, key, value):
        values = self._retired(key)
        values.add(value)
        self.store.set_setting(key, json.dumps(sorted(values)))

    def _measurement_high_water(self):
        try:
            values = json.loads(
                self._internal("measurement_version_high_water")
                or "{}")
        except ValueError:
            values = {}
        return values if isinstance(values, dict) else {}

    def update_settings(self, **values):
        cleaned = d.validate_settings(values)
        with self.store.transaction():
            for key, value in cleaned.items():
                self.store.set_setting(key, value)
        return self.settings()

    def _setting_int(self, key):
        return int(self.settings()[key])

    # -- helpers ----------------------------------------------------
    def _require(self, table, row_id, label):
        d.require_int(row_id, f"{label}_id", 1)
        row = self.store.get(table, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found")
        return row

    def get_client(self, client_id):
        return self._require("clients", client_id, "client")

    def get_garment(self, garment_id):
        return self._require("garments", garment_id, "garment")

    def get_job(self, job_id):
        return self._require("jobs", job_id, "job")

    def get_tailor(self, tailor_id):
        return self._require("tailors", tailor_id, "tailor")

    def get_item(self, item_id):
        return self._require("inventory_items", item_id, "item")

    def _reject_unknown(self, changes, allowed, label):
        unknown = set(changes) - set(allowed)
        if unknown:
            raise ValidationError(
                f"unknown {label} fields: {', '.join(sorted(unknown))}",
                "FIELD")

    def _require_active(self, row, label):
        if not row.get("active", 1):
            raise ConflictError(f"{label} {row['id']} is deactivated",
                                "INACTIVE")

    # -- clients & measurements --------------------------------------
    def add_client(self, name, email="", phone="", source="walk-in",
                   notes=""):
        values = {
            "name": d.require_text(name, "name", 200),
            "email": d.optional_email(email),
            "phone": d.optional_phone(phone),
            "source": d.require_choice(source, "source",
                                       d.CLIENT_SOURCES),
            "notes": d.optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("clients", values)
        return self.get_client(row_id)

    def update_client(self, client_id, **changes):
        allowed = ("name", "email", "phone", "source", "notes",
                   "active")
        self._reject_unknown(changes, allowed, "client")
        cleaned = {}
        if "name" in changes:
            cleaned["name"] = d.require_text(changes["name"], "name", 200)
        if "email" in changes:
            cleaned["email"] = d.optional_email(changes["email"])
        if "phone" in changes:
            cleaned["phone"] = d.optional_phone(changes["phone"])
        if "source" in changes:
            cleaned["source"] = d.require_choice(
                changes["source"], "source", d.CLIENT_SOURCES)
        if "notes" in changes:
            cleaned["notes"] = d.optional_text(changes["notes"], "notes")
        if "active" in changes:
            cleaned["active"] = 1 if changes["active"] else 0
        with self.store.transaction():
            self.get_client(client_id)
            self.store.update("clients", client_id, cleaned)
        return self.get_client(client_id)

    def deactivate_client(self, client_id):
        return self.update_client(client_id, active=False)

    def delete_client(self, client_id):
        with self.store.transaction():
            self.get_client(client_id)
            for table in ("garments", "jobs", "payments", "invoices",
                          "measurement_profiles", "damage_claims"):
                if self.store.all(table, "client_id = ?", (client_id,)):
                    raise ConflictError(
                        f"client {client_id} has {table}; deactivate "
                        f"instead of deleting", "IN_USE")
            self.store.delete("clients", client_id)
        return {"deleted": client_id}

    def list_clients(self, include_inactive=False, search=""):
        rows = self.store.all("clients", order="name, id")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows
                    if needle in r["name"].lower()
                    or needle in r["email"].lower()
                    or needle in r["phone"].lower()]
        return rows

    def add_measurement_profile(self, client_id, label="", notes="",
                                **measurements):
        """Append a new version; old versions are never rewritten."""
        cleaned = d.validate_measurements(measurements)
        with self.store.transaction():
            client = self.get_client(client_id)
            self._require_active(client, "client")
            existing = self.store.all(
                "measurement_profiles", "client_id = ?", (client_id,))
            high = self._measurement_high_water()
            version = max(
                [r["version"] for r in existing]
                + [int(high.get(str(client_id), 0))], default=0) + 1
            high[str(client_id)] = version
            self.store.set_setting(
                "measurement_version_high_water",
                json.dumps(high, sort_keys=True))
            row_id = self.store.insert("measurement_profiles", {
                "client_id": client_id, "version": version,
                "label": d.optional_text(label, "label", 200),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(), **cleaned})
        return self._require("measurement_profiles", row_id,
                             "measurement profile")

    def list_measurement_profiles(self, client_id):
        self.get_client(client_id)
        return self.store.all("measurement_profiles",
                              "client_id = ?", (client_id,),
                              order="version")

    def latest_measurement_profile(self, client_id):
        rows = self.list_measurement_profiles(client_id)
        return rows[-1] if rows else None

    def delete_measurement_profile(self, profile_id):
        with self.store.transaction():
            self._require("measurement_profiles", profile_id,
                          "measurement profile")
            if self.store.all("jobs", "measurement_profile_id = ?",
                              (profile_id,)):
                raise ConflictError(
                    "profile is referenced by a job; versions are "
                    "kept for audit", "IN_USE")
            self.store.delete("measurement_profiles", profile_id)
        return {"deleted": profile_id}

    # -- tailors ------------------------------------------------------
    def add_tailor(self, name, role="tailor", email="", phone="",
                   hourly_rate_cents=0, piece_rate_bps=0, notes=""):
        values = {
            "name": d.require_text(name, "name", 200),
            "role": d.require_choice(role, "role", d.TAILOR_ROLES),
            "email": d.optional_email(email),
            "phone": d.optional_phone(phone),
            "hourly_rate_cents": d.require_money(
                hourly_rate_cents, "hourly_rate_cents"),
            "piece_rate_bps": d.require_int(
                piece_rate_bps, "piece_rate_bps", 0, 10000),
            "notes": d.optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("tailors", values)
        return self.get_tailor(row_id)

    def update_tailor(self, tailor_id, **changes):
        allowed = ("name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_bps", "notes",
                   "active")
        self._reject_unknown(changes, allowed, "tailor")
        cleaned = {}
        if "name" in changes:
            cleaned["name"] = d.require_text(changes["name"], "name", 200)
        if "role" in changes:
            cleaned["role"] = d.require_choice(
                changes["role"], "role", d.TAILOR_ROLES)
        if "email" in changes:
            cleaned["email"] = d.optional_email(changes["email"])
        if "phone" in changes:
            cleaned["phone"] = d.optional_phone(changes["phone"])
        if "hourly_rate_cents" in changes:
            cleaned["hourly_rate_cents"] = d.require_money(
                changes["hourly_rate_cents"], "hourly_rate_cents")
        if "piece_rate_bps" in changes:
            cleaned["piece_rate_bps"] = d.require_int(
                changes["piece_rate_bps"], "piece_rate_bps", 0, 10000)
        if "notes" in changes:
            cleaned["notes"] = d.optional_text(changes["notes"], "notes")
        if "active" in changes:
            cleaned["active"] = 1 if changes["active"] else 0
        with self.store.transaction():
            self.get_tailor(tailor_id)
            self.store.update("tailors", tailor_id, cleaned)
        return self.get_tailor(tailor_id)

    def deactivate_tailor(self, tailor_id):
        return self.update_tailor(tailor_id, active=False)

    def delete_tailor(self, tailor_id):
        with self.store.transaction():
            self.get_tailor(tailor_id)
            if self.store.all("job_assignments", "tailor_id = ?",
                              (tailor_id,)) or self.store.all(
                                  "fittings", "tailor_id = ?",
                                  (tailor_id,)):
                raise ConflictError(
                    "tailor has assignments/fittings; deactivate "
                    "instead", "IN_USE")
            self.store.delete("tailors", tailor_id)
        return {"deleted": tailor_id}

    def list_tailors(self, include_inactive=False):
        rows = self.store.all("tailors", order="name, id")
        return rows if include_inactive else \
            [r for r in rows if r["active"]]

    # -- price list ---------------------------------------------------
    def add_price_item(self, code, name, alteration_type="other",
                       garment_type="other", base_cents=0,
                       turnaround_days=7, notes=""):
        values = {
            "code": d.validate_tag(code, "code"),
            "name": d.require_text(name, "name", 200),
            "alteration_type": d.require_choice(
                alteration_type, "alteration_type", d.ALTERATION_TYPES),
            "garment_type": d.require_choice(
                garment_type, "garment_type", d.GARMENT_TYPES),
            "base_cents": d.require_money(base_cents, "base_cents"),
            "turnaround_days": d.require_int(
                turnaround_days, "turnaround_days", 0, 365),
            "notes": d.optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        with self.store.transaction():
            if self.store.find("price_list", "code", values["code"]) \
                    or values["code"] in self._retired(
                        "retired_price_codes"):
                raise ConflictError(
                    f"price code {values['code']} was already used; "
                    f"codes are never reused", "DUPLICATE")
            row_id = self.store.insert("price_list", values)
        return self._require("price_list", row_id, "price item")

    def update_price_item(self, price_id, **changes):
        allowed = ("name", "alteration_type", "garment_type",
                   "base_cents", "turnaround_days", "notes", "active")
        self._reject_unknown(changes, allowed, "price item")
        cleaned = {}
        if "name" in changes:
            cleaned["name"] = d.require_text(changes["name"], "name", 200)
        if "alteration_type" in changes:
            cleaned["alteration_type"] = d.require_choice(
                changes["alteration_type"], "alteration_type",
                d.ALTERATION_TYPES)
        if "garment_type" in changes:
            cleaned["garment_type"] = d.require_choice(
                changes["garment_type"], "garment_type",
                d.GARMENT_TYPES)
        if "base_cents" in changes:
            cleaned["base_cents"] = d.require_money(
                changes["base_cents"], "base_cents")
        if "turnaround_days" in changes:
            cleaned["turnaround_days"] = d.require_int(
                changes["turnaround_days"], "turnaround_days", 0, 365)
        if "notes" in changes:
            cleaned["notes"] = d.optional_text(changes["notes"], "notes")
        if "active" in changes:
            cleaned["active"] = 1 if changes["active"] else 0
        with self.store.transaction():
            self._require("price_list", price_id, "price item")
            self.store.update("price_list", price_id, cleaned)
        return self._require("price_list", price_id, "price item")

    def deactivate_price_item(self, price_id):
        return self.update_price_item(price_id, active=False)

    def delete_price_item(self, price_id):
        with self.store.transaction():
            row = self._require("price_list", price_id, "price item")
            if self.store.all("job_lines", "price_list_id = ?",
                              (price_id,)):
                raise ConflictError(
                    "price item is used by job lines; deactivate "
                    "instead", "IN_USE")
            self._retire("retired_price_codes", row["code"])
            self.store.delete("price_list", price_id)
        return {"deleted": price_id}

    def list_price_items(self, include_inactive=False,
                         alteration_type=None):
        rows = self.store.all("price_list", order="code")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        if alteration_type:
            d.require_choice(alteration_type, "alteration_type",
                             d.ALTERATION_TYPES)
            rows = [r for r in rows
                    if r["alteration_type"] == alteration_type]
        return rows

    def find_price_item(self, code):
        row = self.store.find("price_list", "code",
                              d.validate_tag(code, "code"))
        if row is None:
            raise NotFoundError(f"price code {code} not found")
        return row

    # -- garments -----------------------------------------------------
    def add_garment(self, client_id, tag, garment_type="other",
                    description="", brand="", colour="",
                    size_label="", condition="good",
                    declared_value_cents=0, intake_on="", notes=""):
        """Intake a garment. Tags are unique forever, even after
        pickup/disposal, so a tag can never point at two garments."""
        values = {
            "client_id": client_id,
            "tag": d.validate_tag(tag),
            "garment_type": d.require_choice(
                garment_type, "garment_type", d.GARMENT_TYPES),
            "description": d.optional_text(description, "description"),
            "brand": d.optional_text(brand, "brand", 200),
            "colour": d.optional_text(colour, "colour", 100),
            "size_label": d.optional_text(size_label, "size_label", 50),
            "condition": d.require_choice(
                condition, "condition", d.GARMENT_CONDITIONS),
            "declared_value_cents": d.require_money(
                declared_value_cents, "declared_value_cents"),
            "intake_on": d.date_str(intake_on, "intake_on",
                                    required=False) or
            self.today().isoformat(),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            client = self.get_client(client_id)
            self._require_active(client, "client")
            if self.store.find("garments", "tag", values["tag"]) \
                    or values["tag"] in self._retired("retired_tags"):
                raise ConflictError(
                    f"garment tag {values['tag']} was already used; "
                    f"tags are never reused", "DUPLICATE")
            row_id = self.store.insert("garments", values)
        return self.get_garment(row_id)

    def update_garment(self, garment_id, **changes):
        # Tag and client are identity: never editable.
        allowed = ("garment_type", "description", "brand", "colour",
                   "size_label", "condition", "declared_value_cents",
                   "notes")
        self._reject_unknown(changes, allowed, "garment")
        cleaned = {}
        if "garment_type" in changes:
            cleaned["garment_type"] = d.require_choice(
                changes["garment_type"], "garment_type",
                d.GARMENT_TYPES)
        for field, limit in (("description", 2000), ("brand", 200),
                             ("colour", 100), ("size_label", 50),
                             ("notes", 2000)):
            if field in changes:
                cleaned[field] = d.optional_text(
                    changes[field], field, limit)
        if "condition" in changes:
            cleaned["condition"] = d.require_choice(
                changes["condition"], "condition",
                d.GARMENT_CONDITIONS)
        if "declared_value_cents" in changes:
            cleaned["declared_value_cents"] = d.require_money(
                changes["declared_value_cents"],
                "declared_value_cents")
        with self.store.transaction():
            self.get_garment(garment_id)
            self.store.update("garments", garment_id, cleaned)
        return self.get_garment(garment_id)

    def delete_garment(self, garment_id):
        with self.store.transaction():
            garment = self.get_garment(garment_id)
            if self.store.all("jobs", "garment_id = ?", (garment_id,)) \
                    or self.store.all("damage_claims",
                                      "garment_id = ?", (garment_id,)):
                raise ConflictError(
                    "garment has jobs/claims; its tag history must "
                    "be kept", "IN_USE")
            self._retire("retired_tags", garment["tag"])
            self.store.delete("garments", garment_id)
        return {"deleted": garment_id}

    def list_garments(self, client_id=None, tag=None):
        rows = self.store.all("garments", order="id")
        if client_id is not None:
            rows = [r for r in rows if r["client_id"] == client_id]
        if tag:
            rows = [r for r in rows if r["tag"] == tag]
        return rows

    def find_garment_by_tag(self, tag):
        row = self.store.find("garments", "tag", d.validate_tag(tag))
        if row is None:
            raise NotFoundError(f"garment tag {tag} not found")
        return row

    # -- jobs ---------------------------------------------------------
    def _rush_percent_for(self, tier):
        if tier == "rush":
            return self._setting_int("rush_percent")
        if tier == "express":
            return self._setting_int("express_percent")
        return 0

    def create_job(self, client_id, garment_id, promised_on="",
                   rush_tier="none", discount_cents=0, intake_on="",
                   measurement_profile_id=None, currency=None,
                   notes="", lines=None):
        """Create a job in intake, optionally with priced lines.

        ``lines`` is a list of dicts: {price_code|price_list_id|
        description, alteration_type, quantity, unit_cents}.
        A line priced from the price list snapshots its base price;
        later price-list edits never rewrite existing jobs.
        """
        rush_tier = d.require_choice(rush_tier, "rush_tier",
                                     d.RUSH_TIERS)
        intake = d.date_str(intake_on, "intake_on", required=False) \
            or self.today().isoformat()
        promised = d.date_str(promised_on, "promised_on",
                              required=False)
        if promised and promised < intake:
            raise ValidationError(
                "promised_on cannot be before intake_on", "DATE")
        values = {
            "client_id": client_id, "garment_id": garment_id,
            "measurement_profile_id": measurement_profile_id,
            "status": "intake", "rush_tier": rush_tier,
            "rush_percent": self._rush_percent_for(rush_tier),
            "discount_cents": d.require_money(
                discount_cents, "discount_cents"),
            "deposit_percent": self._setting_int("deposit_percent"),
            "intake_on": intake, "promised_on": promised,
            "currency": d.validate_currency(
                currency or self.settings()["currency"]),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            client = self.get_client(client_id)
            self._require_active(client, "client")
            garment = self.get_garment(garment_id)
            if garment["client_id"] != client_id:
                raise ConflictError(
                    "garment belongs to a different client", "OWNER")
            # One live job per garment: it cannot be in two workrooms.
            for other in self.store.all(
                    "jobs", "garment_id = ?", (garment_id,)):
                if other["status"] not in d.TERMINAL_JOB_STATUSES:
                    raise ConflictError(
                        f"garment already has live job "
                        f"{other['id']} ({other['status']})",
                        "GARMENT_BUSY")
            if measurement_profile_id is not None:
                profile = self._require(
                    "measurement_profiles", measurement_profile_id,
                    "measurement profile")
                if profile["client_id"] != client_id:
                    raise ConflictError(
                        "measurement profile belongs to a different "
                        "client", "OWNER")
            job_id = self.store.insert("jobs", values)
            for line in lines or []:
                self._insert_job_line(job_id, **line)
            self._check_discount(job_id)
        return self.job_detail(job_id)

    def _check_discount(self, job_id):
        job = self.get_job(job_id)
        totals = self._job_totals(job)
        if totals["subtotal_cents"] + totals["rush_cents"] > \
                d.MAX_MONEY_CENTS:
            raise ValidationError("job total is too large", "MONEY")
        if job["discount_cents"] > totals["subtotal_cents"] + \
                totals["rush_cents"]:
            raise ValidationError(
                "discount exceeds subtotal plus rush fee", "RANGE")

    def _insert_job_line(self, job_id, price_code=None,
                         price_list_id=None, description="",
                         alteration_type=None, quantity=1,
                         unit_cents=None, notes=""):
        price_row = None
        if price_code:
            price_row = self.find_price_item(price_code)
        elif price_list_id is not None:
            price_row = self._require("price_list", price_list_id,
                                      "price item")
        if price_row is not None:
            self._require_active(price_row, "price item")
            if unit_cents is None:
                unit_cents = price_row["base_cents"]
            if not description:
                description = price_row["name"]
            if alteration_type is None:
                alteration_type = price_row["alteration_type"]
        quantity = d.require_int(quantity, "quantity", 1, 10000)
        unit = d.require_money(unit_cents if unit_cents is not None
                               else 0, "unit_cents")
        values = {
            "job_id": job_id,
            "price_list_id": price_row["id"] if price_row else None,
            "alteration_type": d.require_choice(
                alteration_type or "other", "alteration_type",
                d.ALTERATION_TYPES),
            "description": d.require_text(description, "description",
                                          500),
            "quantity": quantity, "unit_cents": unit,
            "line_total_cents": quantity * unit,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        if values["line_total_cents"] > d.MAX_MONEY_CENTS:
            raise ValidationError("line total is too large", "MONEY")
        return self.store.insert("job_lines", values)

    def _require_job_editable(self, job, action="edit"):
        if job["status"] in d.TERMINAL_JOB_STATUSES:
            raise ConflictError(
                f"cannot {action} a {job['status']} job", "STATE")

    def _require_job_pricing_open(self, job, action="reprice"):
        self._require_job_editable(job, action)
        if job["status"] in ("ready", "unclaimed"):
            raise ConflictError(
                f"cannot {action} a {job['status']} job; its price "
                f"is frozen at the rail (use a payment or refund "
                f"to correct money)", "STATE")

    def add_job_line(self, job_id, **line):
        with self.store.transaction():
            job = self.get_job(job_id)
            self._require_job_pricing_open(job, "add lines to")
            line_id = self._insert_job_line(job_id, **line)
            self._check_discount(job_id)
        return self._require("job_lines", line_id, "job line")

    def update_job_line(self, line_id, **changes):
        allowed = ("description", "alteration_type", "quantity",
                   "unit_cents", "notes")
        self._reject_unknown(changes, allowed, "job line")
        with self.store.transaction():
            line = self._require("job_lines", line_id, "job line")
            job = self.get_job(line["job_id"])
            self._require_job_pricing_open(job, "edit lines of")
            cleaned = dict(line)
            cleaned.update(changes)
            quantity = d.require_int(cleaned["quantity"], "quantity",
                                     1, 10000)
            unit = d.require_money(cleaned["unit_cents"], "unit_cents")
            if quantity * unit > d.MAX_MONEY_CENTS:
                raise ValidationError("line total is too large",
                                      "MONEY")
            self.store.update("job_lines", line_id, {
                "description": d.require_text(
                    cleaned["description"], "description", 500),
                "alteration_type": d.require_choice(
                    cleaned["alteration_type"], "alteration_type",
                    d.ALTERATION_TYPES),
                "quantity": quantity, "unit_cents": unit,
                "line_total_cents": quantity * unit,
                "notes": d.optional_text(cleaned["notes"], "notes"),
            })
            self._check_discount(job["id"])
        return self._require("job_lines", line_id, "job line")

    def delete_job_line(self, line_id):
        with self.store.transaction():
            line = self._require("job_lines", line_id, "job line")
            job = self.get_job(line["job_id"])
            self._require_job_pricing_open(job, "delete lines of")
            self.store.delete("job_lines", line_id)
            self._check_discount(job["id"])
        return {"deleted": line_id}

    def list_job_lines(self, job_id):
        self.get_job(job_id)
        return self.store.all("job_lines", "job_id = ?", (job_id,))

    def _accrued_storage(self, job, as_of=None):
        """Storage accrued through as_of (default today). Accrual
        stops at pickup/disposal; cancelled jobs never accrue."""
        if not job.get("ready_on") or job["status"] == "cancelled":
            return 0
        if job["status"] in ("ready", "unclaimed"):
            end = as_of or self.today()
        elif job["status"] == "picked-up":
            end = d.parse_date(job["picked_up_on"], "picked_up_on",
                               required=False) or self.today()
            if as_of is not None:
                end = min(end, as_of)
        elif job["status"] == "disposed":
            end = d.parse_date(job.get("disposed_on", ""),
                               "disposed_on", required=False)
            if end is None:
                # Legacy disposed jobs have no disposal date; only
                # assessed charges count for them.
                return 0
            if as_of is not None:
                end = min(end, as_of)
        else:
            return 0
        return d.storage_fee_cents(
            job["ready_on"], end,
            self._setting_int("storage_grace_days"),
            self._setting_int("storage_fee_cents_per_day"))

    def _job_totals(self, job, as_of=None):
        lines = self.store.all("job_lines", "job_id = ?",
                               (job["id"],))
        subtotal = sum(l["line_total_cents"] for l in lines)
        rush = d.percent_of(subtotal, job["rush_percent"])
        total = subtotal + rush - job["discount_cents"]
        payments = self.store.all("payments", "job_id = ?",
                                  (job["id"],))
        paid = sum(p["amount_cents"] for p in payments
                   if p["paid_on"]
                   and p["label"] not in ("refund",
                                          "damage-settlement"))
        refunded = sum(p["amount_cents"] for p in payments
                       if p["paid_on"] and p["label"] == "refund")
        # Assessed storage charges are amounts due; a paid
        # storage-fee payment (recording the charge, or a new
        # payment with that label) is money received against them,
        # never a second charge.
        assessed = sum(p["amount_cents"] for p in payments
                       if p["label"] == "storage-fee"
                       and p.get("is_charge"))
        accrued = self._accrued_storage(job, as_of)
        unassessed = max(0, accrued - assessed)
        storage_fees = assessed + unassessed
        if job["status"] == "cancelled":
            # Work is no longer owed; money still held is a
            # liability owed back to the client (negative balance).
            balance = refunded - paid
        else:
            # Balance: work total + storage fees (assessed and
            # accrued-but-unassessed), less money received, plus
            # refunds handed back.
            balance = total + storage_fees - paid + refunded
        deposit_percent = job.get("deposit_percent")
        if deposit_percent is None:
            deposit_percent = self._setting_int("deposit_percent")
        deposit_due = d.percent_of(total, deposit_percent)
        return {
            "subtotal_cents": subtotal, "rush_cents": rush,
            "discount_cents": job["discount_cents"],
            "total_cents": total,
            "storage_fees_cents": storage_fees,
            "storage_assessed_cents": assessed,
            "storage_accrued_cents": accrued,
            "storage_unassessed_cents": unassessed,
            "paid_cents": paid, "refunded_cents": refunded,
            "balance_cents": balance,
            "deposit_due_cents": deposit_due,
            "deposit_paid_cents": sum(
                p["amount_cents"] for p in payments
                if p["paid_on"] and p["label"] == "deposit"),
            "lines": len(lines),
        }

    def job_detail(self, job_id):
        job = dict(self.get_job(job_id))
        job.update(self._job_totals(job))
        job["line_items"] = self.list_job_lines(job_id)
        today = self.today().isoformat()
        job["overdue"] = bool(
            job["promised_on"] and job["promised_on"] < today
            and job["status"] in d.OPEN_JOB_STATUSES)
        job["days_overdue"] = (
            (d.parse_date(today) - d.parse_date(job["promised_on"])).days
            if job["overdue"] else 0)
        return job

    def update_job(self, job_id, **changes):
        allowed = ("promised_on", "rush_tier", "discount_cents",
                   "notes", "measurement_profile_id")
        self._reject_unknown(changes, allowed, "job")
        with self.store.transaction():
            job = self.get_job(job_id)
            self._require_job_editable(job)
            if job["status"] in ("ready", "unclaimed") and \
                    set(changes) & {"rush_tier", "discount_cents"}:
                raise ConflictError(
                    f"cannot reprice a {job['status']} job; its "
                    f"price is frozen at the rail", "STATE")
            cleaned = {}
            if "promised_on" in changes:
                promised = d.date_str(changes["promised_on"],
                                      "promised_on", required=False)
                if promised and promised < job["intake_on"]:
                    raise ValidationError(
                        "promised_on cannot be before intake_on",
                        "DATE")
                cleaned["promised_on"] = promised
            if "rush_tier" in changes:
                tier = d.require_choice(changes["rush_tier"],
                                        "rush_tier", d.RUSH_TIERS)
                cleaned["rush_tier"] = tier
                cleaned["rush_percent"] = self._rush_percent_for(tier)
            if "discount_cents" in changes:
                cleaned["discount_cents"] = d.require_money(
                    changes["discount_cents"], "discount_cents")
            if "notes" in changes:
                cleaned["notes"] = d.optional_text(changes["notes"],
                                                   "notes")
            if "measurement_profile_id" in changes:
                profile_id = changes["measurement_profile_id"]
                if profile_id is not None:
                    profile = self._require(
                        "measurement_profiles", profile_id,
                        "measurement profile")
                    if profile["client_id"] != job["client_id"]:
                        raise ConflictError(
                            "measurement profile belongs to a "
                            "different client", "OWNER")
                cleaned["measurement_profile_id"] = profile_id
            self.store.update("jobs", job_id, cleaned)
            self._check_discount(job_id)
        return self.job_detail(job_id)

    def set_job_status(self, job_id, status, allow_unpaid=False,
                       override_reason="", on=None):
        """Guarded pipeline transition.

        ready stamps ready_on (storage clock); picked-up is refused
        while a balance is owed unless allow_unpaid with a reason;
        disposed is only reachable from unclaimed after the
        unclaimed_days policy window.
        """
        d.require_choice(status, "status", d.JOB_STATUSES)
        when = d.date_str(on, "on", required=False) \
            or self.today().isoformat()
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["intake_on"] and when < job["intake_on"]:
                raise ValidationError(
                    "status date cannot be before intake_on "
                    f"({job['intake_on']})", "DATE")
            if status in ("unclaimed", "disposed", "picked-up") \
                    and job["ready_on"] and when < job["ready_on"]:
                raise ValidationError(
                    "status date cannot be before ready_on "
                    f"({job['ready_on']})", "DATE")
            allowed = d.STATUS_TRANSITIONS[job["status"]]
            if status not in allowed:
                raise ConflictError(
                    f"job cannot move {job['status']} -> {status}; "
                    f"allowed: {', '.join(allowed) or 'none'}",
                    "TRANSITION")
            cleaned = {"status": status}
            if status == "ready":
                if not self.list_job_lines(job_id):
                    raise ConflictError(
                        "job has no priced work lines; cannot mark "
                        "ready", "STATE")
                cleaned["ready_on"] = when
            if status == "unclaimed":
                ready_on = job["ready_on"] or when
                days = (d.parse_date(when)
                        - d.parse_date(ready_on)).days
                if days < self._setting_int("storage_grace_days"):
                    raise ConflictError(
                        f"job is still inside the "
                        f"{self._setting_int('storage_grace_days')}-day "
                        f"grace period ({days} days ready)",
                        "STATE")
            if status == "disposed":
                ready_on = job["ready_on"]
                if not ready_on:
                    raise ConflictError(
                        "job was never marked ready", "STATE")
                days = (d.parse_date(when)
                        - d.parse_date(ready_on)).days
                if days < self._setting_int("unclaimed_days"):
                    raise ConflictError(
                        f"disposal allowed after "
                        f"{self._setting_int('unclaimed_days')} days "
                        f"unclaimed; only {days} days so far",
                        "STATE")
            if status == "picked-up":
                # Accrued-but-unassessed storage fees block pickup
                # exactly like assessed ones.
                totals = self._job_totals(
                    job, as_of=d.parse_date(when))
                if totals["balance_cents"] > 0 and not allow_unpaid:
                    raise ConflictError(
                        f"unpaid balance of "
                        f"{totals['balance_cents']} cents; collect "
                        f"payment or pass allow_unpaid with a reason",
                        "UNPAID_PICKUP")
                if totals["balance_cents"] > 0 and allow_unpaid and \
                        not str(override_reason).strip():
                    raise ValidationError(
                        "override_reason is required for an unpaid "
                        "pickup", "REQUIRED")
                cleaned["picked_up_on"] = when
                self._freeze_storage(job, when)
                if override_reason:
                    cleaned["notes"] = (
                        job["notes"] + f"\nUnpaid pickup override: "
                        f"{override_reason}").strip()
            if status == "disposed":
                cleaned["disposed_on"] = when
                self._freeze_storage(job, when)
            if status == "cancelled":
                # Free the diary and the bench.
                for fitting in self.store.all(
                        "fittings", "job_id = ?", (job_id,)):
                    if fitting["status"] == "scheduled":
                        self.store.update(
                            "fittings", fitting["id"],
                            {"status": "cancelled"})
                for assignment in self.store.all(
                        "job_assignments", "job_id = ?", (job_id,)):
                    if assignment["status"] in ("assigned",
                                                "in-progress"):
                        self.store.update(
                            "job_assignments", assignment["id"],
                            {"status": "cancelled"})
            self.store.update("jobs", job_id, cleaned)
        return self.job_detail(job_id)

    def cancel_job(self, job_id, on=None):
        return self.set_job_status(job_id, "cancelled", on=on)

    def delete_job(self, job_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if self.store.all("payments", "job_id = ?", (job_id,)) \
                    or self.store.all("invoices", "job_id = ?",
                                      (job_id,)):
                raise ConflictError(
                    "job has payments/invoices; cancel it instead",
                    "IN_USE")
            if any(a["paid_on"] or a["status"] == "done"
                   for a in self.store.all(
                       "job_assignments", "job_id = ?", (job_id,))):
                raise ConflictError(
                    "job has done/paid assignments; payroll "
                    "history must be kept", "IN_USE")
            for table in ("fittings", "job_assignments",
                          "inventory_moves", "damage_claims"):
                for row in self.store.all(table, "job_id = ?",
                                          (job_id,)):
                    if table == "damage_claims":
                        self.store.update(table, row["id"],
                                          {"job_id": None})
                    elif table == "inventory_moves":
                        self.store.update(table, row["id"],
                                          {"job_id": None})
                    else:
                        self.store.delete(table, row["id"])
            for line in self.list_job_lines(job_id):
                self.store.delete("job_lines", line["id"])
            self.store.delete("jobs", job_id)
        return {"deleted": job_id}

    def list_jobs(self, status=None, client_id=None,
                  include_terminal=True):
        rows = self.store.all("jobs", order="promised_on, id")
        if status:
            d.require_choice(status, "status", d.JOB_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if client_id is not None:
            rows = [r for r in rows if r["client_id"] == client_id]
        if not include_terminal:
            rows = [r for r in rows
                    if r["status"] not in d.TERMINAL_JOB_STATUSES]
        return [self.job_detail(r["id"]) for r in rows]

    def overdue_jobs(self, today=None):
        today = today or self.today()
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] in d.OPEN_JOB_STATUSES and \
                    job["promised_on"] and \
                    job["promised_on"] < today.isoformat():
                detail = self.job_detail(job["id"])
                detail["days_overdue"] = (
                    today - d.parse_date(job["promised_on"])).days
                rows.append(detail)
        return sorted(rows, key=lambda r: -r["days_overdue"])

    def ready_jobs(self, today=None):
        today = today or self.today()
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] in ("ready", "unclaimed"):
                detail = self.job_detail(job["id"])
                ready_on = job["ready_on"]
                detail["days_ready"] = (
                    (today - d.parse_date(ready_on)).days
                    if ready_on else 0)
                detail["accrued_storage_cents"] = \
                    d.storage_fee_cents(
                        ready_on, today,
                        self._setting_int("storage_grace_days"),
                        self._setting_int(
                            "storage_fee_cents_per_day")) \
                    if ready_on else 0
                rows.append(detail)
        return sorted(rows, key=lambda r: -r["days_ready"])

    def _freeze_storage(self, job, when):
        """Assess any unassessed accrued storage through ``when``
        (skipping the part already prepaid) so the charge survives
        pickup/disposal as a recorded receivable."""
        accrued = self._accrued_storage(job, d.parse_date(when))
        payments = self.store.all("payments", "job_id = ?",
                                  (job["id"],))
        assessed = sum(p["amount_cents"] for p in payments
                       if p["label"] == "storage-fee"
                       and p.get("is_charge"))
        paid_storage = sum(p["amount_cents"] for p in payments
                           if p["label"] == "storage-fee"
                           and p["paid_on"])
        due = accrued - max(assessed, paid_storage)
        if due > 0:
            self.store.insert("payments", {
                "job_id": job["id"], "client_id": job["client_id"],
                "label": "storage-fee", "amount_cents": due,
                "due_on": when, "paid_on": "", "method": "card",
                "is_charge": 1,
                "notes": f"Storage fee to {when}",
                "created_at": self._stamp()})
            self.store.update(
                "jobs", job["id"],
                {"storage_assessed_through": when})
        return max(0, due)

    def assess_storage_fees(self, job_id, as_of=None):
        """Bill storage days not yet assessed (idempotent per date).
        Fees already prepaid with a storage-fee payment are not
        billed again."""
        asof = d.parse_date(as_of, "as_of", required=False) \
            or self.today()
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "storage fees apply only to ready/unclaimed jobs",
                    "STATE")
            if not job["ready_on"]:
                raise ConflictError("job has no ready_on date",
                                    "STATE")
            if asof.isoformat() < job["ready_on"]:
                raise ValidationError(
                    "as_of cannot be before ready_on", "DATE")
            total_accrued = self._accrued_storage(job, asof)
            due = self._freeze_storage(job, asof.isoformat())
            if due <= 0:
                return {"job_id": job_id, "assessed_cents": 0,
                        "accrued_cents": total_accrued}
            payment_id = self.store.all(
                "payments", "job_id = ?", (job_id,))[-1]["id"]
        return {"job_id": job_id, "assessed_cents": due,
                "accrued_cents": total_accrued,
                "payment_id": payment_id}

    # -- fittings -----------------------------------------------------
    @staticmethod
    def _room_key(room):
        return " ".join(str(room).split()).casefold()

    def _fitting_clash(self, tailor_id, room, starts, ends,
                       exclude_id=None):
        for other in self.store.all("fittings"):
            if other["status"] != "scheduled":
                continue
            if exclude_id and other["id"] == exclude_id:
                continue
            o_start = d.parse_timestamp(other["starts_at"])
            o_end = d.parse_timestamp(other["ends_at"])
            if not (starts < o_end and o_start < ends):
                continue
            if tailor_id is not None and \
                    other["tailor_id"] == tailor_id:
                return ("tailor", other)
            if room and other["room"] and \
                    self._room_key(other["room"]) == \
                    self._room_key(room):
                return ("room", other)
        return None

    def schedule_fitting(self, job_id, starts_at, ends_at,
                         tailor_id=None, kind="first", room="",
                         notes=""):
        starts = self._timestamp(starts_at, "starts_at")
        ends = self._timestamp(ends_at, "ends_at")
        if ends <= starts:
            raise ValidationError(
                "ends_at must be after starts_at", "DATE")
        if (ends - starts) > timedelta(hours=8):
            raise ValidationError(
                "a fitting cannot exceed 8 hours", "DATE")
        kind = d.require_choice(kind, "kind", d.FITTING_KINDS)
        room = " ".join(d.optional_text(room, "room", 100).split())
        with self.store.transaction():
            job = self.get_job(job_id)
            self._require_job_editable(job, "schedule fittings for")
            if tailor_id is not None:
                tailor = self.get_tailor(tailor_id)
                self._require_active(tailor, "tailor")
            clash = self._fitting_clash(tailor_id, room, starts, ends)
            if clash:
                what, other = clash
                raise ConflictError(
                    f"{what} is already booked at that time "
                    f"(fitting {other['id']})", "DOUBLE_BOOKED")
            row_id = self.store.insert("fittings", {
                "job_id": job_id, "tailor_id": tailor_id,
                "kind": kind, "starts_at": starts.isoformat(),
                "ends_at": ends.isoformat(), "room": room,
                "status": "scheduled",
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self._require("fittings", row_id, "fitting")

    def update_fitting(self, fitting_id, **changes):
        allowed = ("starts_at", "ends_at", "tailor_id", "kind",
                   "room", "status", "outcome", "notes")
        self._reject_unknown(changes, allowed, "fitting")
        with self.store.transaction():
            fitting = self._require("fittings", fitting_id, "fitting")
            merged = dict(fitting)
            merged.update(changes)
            starts = self._timestamp(merged["starts_at"], "starts_at")
            ends = self._timestamp(merged["ends_at"], "ends_at")
            if ends <= starts:
                raise ValidationError(
                    "ends_at must be after starts_at", "DATE")
            if (ends - starts) > timedelta(hours=8):
                raise ValidationError(
                    "a fitting cannot exceed 8 hours", "DATE")
            status = d.require_choice(merged["status"], "status",
                                      d.FITTING_STATUSES)
            kind = d.require_choice(merged["kind"], "kind",
                                    d.FITTING_KINDS)
            room = " ".join(
                d.optional_text(merged["room"], "room", 100).split())
            # Cancelled/completed/no-show fittings are final: they
            # cannot be resurrected or rescheduled, only annotated.
            if fitting["status"] != "scheduled":
                scheduling = {"starts_at", "ends_at", "tailor_id",
                              "room", "kind", "status"} & set(changes)
                changed = {k for k in scheduling
                           if changes[k] != fitting[k]}
                if changed:
                    raise ConflictError(
                        f"a {fitting['status']} fitting is final; "
                        f"schedule a new fitting instead", "STATE")
            if status == "scheduled":
                job = self.get_job(fitting["job_id"])
                self._require_job_editable(
                    job, "schedule fittings for")
            if merged["tailor_id"] is not None:
                tailor = self.get_tailor(merged["tailor_id"])
                if status == "scheduled":
                    self._require_active(tailor, "tailor")
            if status == "scheduled":
                clash = self._fitting_clash(
                    merged["tailor_id"], room, starts, ends,
                    exclude_id=fitting_id)
                if clash:
                    what, other = clash
                    raise ConflictError(
                        f"{what} is already booked at that time "
                        f"(fitting {other['id']})", "DOUBLE_BOOKED")
            self.store.update("fittings", fitting_id, {
                "starts_at": starts.isoformat(),
                "ends_at": ends.isoformat(),
                "tailor_id": merged["tailor_id"], "kind": kind,
                "room": room, "status": status,
                "outcome": d.optional_text(merged["outcome"],
                                           "outcome"),
                "notes": d.optional_text(merged["notes"], "notes"),
            })
        return self._require("fittings", fitting_id, "fitting")

    def set_fitting_status(self, fitting_id, status, outcome=""):
        changes = {"status": status}
        if outcome:
            changes["outcome"] = outcome
        return self.update_fitting(fitting_id, **changes)

    def delete_fitting(self, fitting_id):
        with self.store.transaction():
            self._require("fittings", fitting_id, "fitting")
            self.store.delete("fittings", fitting_id)
        return {"deleted": fitting_id}

    def list_fittings(self, job_id=None, tailor_id=None,
                      status=None, upcoming_only=False):
        rows = self.store.all("fittings", order="starts_at, id")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        if tailor_id is not None:
            rows = [r for r in rows if r["tailor_id"] == tailor_id]
        if status:
            d.require_choice(status, "status", d.FITTING_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if upcoming_only:
            now = self.now()
            rows = [r for r in rows
                    if r["status"] == "scheduled"
                    and d.parse_timestamp(r["ends_at"]) >= now]
        return rows

    # -- payments -----------------------------------------------------
    def add_payment(self, job_id, amount_cents, label="payment",
                    due_on="", paid_on=None, method="card",
                    notes="", client_id=None):
        """Record a payment. paid_on=None means paid today;
        paid_on='' means scheduled/unpaid (a receivable)."""
        label = d.require_choice(label, "label", d.PAYMENT_LABELS)
        method = d.require_choice(method, "method",
                                  d.PAYMENT_METHODS)
        amount = d.require_money(amount_cents, "amount_cents",
                                 minimum=1)
        if paid_on is None:
            paid = self.today().isoformat()
        else:
            paid = d.date_str(paid_on, "paid_on", required=False)
        due = d.date_str(due_on, "due_on", required=False)
        with self.store.transaction():
            if job_id is not None:
                job = self.get_job(job_id)
                owner = job["client_id"]
                if client_id is not None and client_id != owner:
                    raise ConflictError(
                        "payment client does not match job client",
                        "OWNER")
                if job["status"] == "cancelled" \
                        and label != "refund":
                    raise ConflictError(
                        "job is cancelled; only refunds can be "
                        "recorded against it", "STATE")
                if label == "refund":
                    totals = self._job_totals(job)
                    held = totals["paid_cents"] - \
                        totals["refunded_cents"]
                    if paid and amount > held:
                        raise ConflictError(
                            f"refund exceeds money held ({held} "
                            f"cents)", "REFUND")
            else:
                if client_id is None:
                    raise ValidationError(
                        "client_id is required without a job",
                        "REQUIRED")
                self.get_client(client_id)
                owner = client_id
            row_id = self.store.insert("payments", {
                "job_id": job_id, "client_id": owner, "label": label,
                "amount_cents": amount, "due_on": due,
                "paid_on": paid, "method": method,
                # An unpaid storage-fee row is a charge (amount
                # due); a paid one is money received.
                "is_charge": 1 if label == "storage-fee"
                and not paid else 0,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self._require("payments", row_id, "payment")

    def record_payment(self, payment_id, paid_on=None, method=None):
        with self.store.transaction():
            payment = self._require("payments", payment_id, "payment")
            if payment["paid_on"]:
                raise ConflictError(
                    "payment is already recorded as paid", "STATE")
            if payment["label"] == "refund" and payment["job_id"]:
                job = self.get_job(payment["job_id"])
                totals = self._job_totals(job)
                held = totals["paid_cents"] - totals["refunded_cents"]
                if payment["amount_cents"] > held:
                    raise ConflictError(
                        "refund exceeds money held", "REFUND")
            cleaned = {"paid_on": d.date_str(
                paid_on, "paid_on", required=False)
                or self.today().isoformat()}
            if method:
                cleaned["method"] = d.require_choice(
                    method, "method", d.PAYMENT_METHODS)
            self.store.update("payments", payment_id, cleaned)
        return self._require("payments", payment_id, "payment")

    def update_payment(self, payment_id, **changes):
        allowed = ("amount_cents", "label", "due_on", "method",
                   "notes")
        self._reject_unknown(changes, allowed, "payment")
        with self.store.transaction():
            payment = self._require("payments", payment_id, "payment")
            if payment["paid_on"]:
                raise ConflictError(
                    "paid payments are history and cannot be edited",
                    "STATE")
            if payment.get("is_charge"):
                raise ConflictError(
                    "assessed storage charges cannot be edited; "
                    "record payment against them instead", "STATE")
            cleaned = {}
            if "amount_cents" in changes:
                cleaned["amount_cents"] = d.require_money(
                    changes["amount_cents"], "amount_cents", minimum=1)
            if "label" in changes:
                cleaned["label"] = d.require_choice(
                    changes["label"], "label", d.PAYMENT_LABELS)
                cleaned["is_charge"] = 1 if \
                    cleaned["label"] == "storage-fee" else 0
            if "due_on" in changes:
                cleaned["due_on"] = d.date_str(
                    changes["due_on"], "due_on", required=False)
            if "method" in changes:
                cleaned["method"] = d.require_choice(
                    changes["method"], "method", d.PAYMENT_METHODS)
            if "notes" in changes:
                cleaned["notes"] = d.optional_text(changes["notes"],
                                                   "notes")
            self.store.update("payments", payment_id, cleaned)
        return self._require("payments", payment_id, "payment")

    def delete_payment(self, payment_id):
        with self.store.transaction():
            payment = self._require("payments", payment_id, "payment")
            if payment["paid_on"]:
                raise ConflictError(
                    "paid payments are history and cannot be deleted",
                    "STATE")
            if payment.get("is_charge"):
                raise ConflictError(
                    "assessed storage charges cannot be deleted",
                    "STATE")
            self.store.delete("payments", payment_id)
        return {"deleted": payment_id}

    def list_payments(self, job_id=None, client_id=None,
                      unpaid_only=False):
        rows = self.store.all("payments", order="id")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        if client_id is not None:
            rows = [r for r in rows if r["client_id"] == client_id]
        if unpaid_only:
            rows = [r for r in rows if not r["paid_on"]]
        return rows

    def overdue_payments(self, today=None):
        today = (today or self.today()).isoformat()
        rows = []
        for payment in self.store.all("payments"):
            if payment["paid_on"] or not payment["due_on"]:
                continue
            if payment["label"] in ("refund", "damage-settlement"):
                continue  # money owed out, not a receivable
            if payment["due_on"] < today:
                row = dict(payment)
                row["days_overdue"] = (
                    d.parse_date(today)
                    - d.parse_date(payment["due_on"])).days
                rows.append(row)
        return sorted(rows, key=lambda r: -r["days_overdue"])

    def client_balance(self, client_id):
        """Balances grouped by currency, never summed across
        currencies. Top-level figures are the studio currency;
        ``by_currency`` carries every currency. Cancelled jobs
        contribute money held/refunded (a liability), not work
        totals."""
        self.get_client(client_id)
        jobs = [self.job_detail(j["id"]) for j in
                self.store.all("jobs", "client_id = ?", (client_id,))]
        by_currency = {}
        for job in jobs:
            entry = by_currency.setdefault(job["currency"], {
                "currency": job["currency"], "jobs": 0,
                "total_cents": 0, "storage_fees_cents": 0,
                "paid_cents": 0,
                "refunded_cents": 0, "balance_cents": 0,
                "held_on_cancelled_cents": 0})
            entry["jobs"] += 1
            if job["status"] != "cancelled":
                entry["total_cents"] += job["total_cents"]
                entry["storage_fees_cents"] += \
                    job["storage_fees_cents"]
            else:
                entry["held_on_cancelled_cents"] += max(
                    0, job["paid_cents"] - job["refunded_cents"])
            entry["paid_cents"] += job["paid_cents"]
            entry["refunded_cents"] += job["refunded_cents"]
            entry["balance_cents"] += job["balance_cents"]
        studio = self.settings()["currency"]
        head = by_currency.get(studio, {
            "total_cents": 0, "storage_fees_cents": 0,
            "paid_cents": 0, "refunded_cents": 0,
            "balance_cents": 0, "held_on_cancelled_cents": 0})
        return {
            "client_id": client_id,
            "currency": studio,
            "jobs": len(jobs),
            "total_cents": head["total_cents"],
            "storage_fees_cents": head["storage_fees_cents"],
            "paid_cents": head["paid_cents"],
            "refunded_cents": head["refunded_cents"],
            "balance_cents": head["balance_cents"],
            "held_on_cancelled_cents":
                head["held_on_cancelled_cents"],
            "by_currency": by_currency,
            "mixed_currencies": len(by_currency) > 1,
        }

    # -- invoices -----------------------------------------------------
    def _next_invoice_number(self):
        highest = 0
        try:
            highest = int(self._internal("invoice_high_water") or 0)
        except ValueError:
            highest = 0
        for invoice in self.store.all("invoices"):
            number = invoice["number"]
            if number.startswith("INV-"):
                try:
                    highest = max(highest, int(number[4:]))
                except ValueError:
                    continue
        return f"INV-{highest + 1:04d}"

    def create_invoice(self, client_id, lines, job_id=None,
                       issued_on=None, due_on=None, notes=""):
        """Sequential VAT invoice; numbers are never reused, even
        after voiding. Lines: {description, quantity, unit_cents,
        vat_bps?} with unit prices net of VAT."""
        if not lines:
            raise ValidationError(
                "an invoice needs at least one line", "REQUIRED")
        if len(lines) > 1000:
            raise ValidationError(
                "an invoice cannot exceed 1000 lines", "RANGE")
        issued = d.date_str(issued_on, "issued_on", required=False) \
            or self.today().isoformat()
        if due_on:
            due = d.date_str(due_on, "due_on")
        else:
            due = (d.parse_date(issued) + timedelta(
                days=self._setting_int("invoice_due_days"))
            ).isoformat()
        if due < issued:
            raise ValidationError(
                "due_on cannot be before issued_on", "DATE")
        default_vat = self._setting_int("vat_bps")
        prepared = []
        for line in lines:
            quantity = d.require_int(line.get("quantity", 1),
                                     "quantity", 1, 10000)
            unit = d.require_money(line.get("unit_cents", 0),
                                   "unit_cents")
            vat_bps = d.require_int(line.get("vat_bps", default_vat),
                                    "vat_bps", 0, 10000)
            net = quantity * unit
            if net > d.MAX_MONEY_CENTS:
                raise ValidationError(
                    "invoice line total is too large", "MONEY")
            gross, vat = d.add_vat(net, vat_bps)
            if gross > d.MAX_MONEY_CENTS:
                raise ValidationError(
                    "invoice line total is too large", "MONEY")
            prepared.append({
                "description": d.require_text(
                    line.get("description", ""), "description", 500),
                "quantity": quantity, "unit_cents": unit,
                "vat_bps": vat_bps, "line_total_cents": gross,
                "line_vat_cents": vat})
        subtotal = sum(p["line_total_cents"] - p["line_vat_cents"]
                       for p in prepared)
        vat_total = sum(p["line_vat_cents"] for p in prepared)
        total = subtotal + vat_total
        if total <= 0:
            raise ValidationError(
                "invoice total must be more than zero", "MONEY")
        if total > d.MAX_MONEY_CENTS or \
                subtotal > d.MAX_MONEY_CENTS:
            raise ValidationError("invoice total is too large",
                                  "MONEY")
        with self.store.transaction():
            self.get_client(client_id)
            currency = self.settings()["currency"]
            if job_id is not None:
                job = self.get_job(job_id)
                if job["client_id"] != client_id:
                    raise ConflictError(
                        "invoice client does not match job client",
                        "OWNER")
                if job["status"] == "cancelled":
                    raise ConflictError(
                        "cannot invoice a cancelled job", "STATE")
                for other in self.store.all(
                        "invoices", "job_id = ?", (job_id,)):
                    if other["status"] != "void":
                        raise ConflictError(
                            f"job already has live invoice "
                            f"{other['number']}; void it before "
                            f"reissuing", "DUPLICATE")
                currency = job["currency"]
            number = self._next_invoice_number()
            self.store.set_setting(
                "invoice_high_water", str(int(number[4:])))
            invoice_id = self.store.insert("invoices", {
                "number": number,
                "job_id": job_id, "client_id": client_id,
                "issued_on": issued, "due_on": due, "status": "open",
                "currency": currency, "subtotal_cents": subtotal,
                "vat_cents": vat_total, "total_cents": total,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for line in prepared:
                self.store.insert("invoice_lines", {
                    "invoice_id": invoice_id,
                    "created_at": self._stamp(), **line})
        return self.get_invoice(invoice_id)

    def invoice_for_job(self, job_id, issued_on=None, due_on=None):
        """Invoice the job's work lines (net of discount, plus rush
        as its own line) at the studio VAT rate."""
        job = self.get_job(job_id)
        totals = self._job_totals(job)
        lines = [{
            "description": line["description"],
            "quantity": line["quantity"],
            "unit_cents": line["unit_cents"],
        } for line in self.list_job_lines(job_id)]
        if totals["rush_cents"]:
            lines.append({
                "description": f"Rush fee ({job['rush_tier']} "
                               f"{job['rush_percent']}%)",
                "quantity": 1, "unit_cents": totals["rush_cents"]})
        if job["discount_cents"]:
            # Negative lines are not allowed; fold the discount
            # into reduced unit prices instead. A remainder that
            # does not divide by quantity splits the line into two
            # unit-price tiers so the total stays exact.
            remaining = job["discount_cents"]
            allocated = []
            for line in lines:
                cut = min(remaining,
                          line["quantity"] * line["unit_cents"])
                remaining -= cut
                if not cut:
                    allocated.append(line)
                    continue
                per, extra = divmod(cut, line["quantity"])
                base_unit = line["unit_cents"] - per
                if extra:
                    allocated.append({
                        **line, "quantity": line["quantity"] - extra,
                        "unit_cents": base_unit})
                    allocated.append({
                        **line, "quantity": extra,
                        "unit_cents": base_unit - 1})
                else:
                    allocated.append({**line,
                                      "unit_cents": base_unit})
            if remaining:
                raise ConflictError(
                    "discount cannot be allocated across lines for "
                    "invoicing; invoice manually", "STATE")
            lines = [l for l in allocated if l["quantity"] > 0]
        if not lines:
            raise ConflictError(
                "job has no work lines to invoice", "STATE")
        return self.create_invoice(job["client_id"], lines,
                                   job_id=job_id,
                                   issued_on=issued_on, due_on=due_on)

    def get_invoice(self, invoice_id):
        invoice = dict(self._require("invoices", invoice_id,
                                     "invoice"))
        invoice["line_items"] = self.store.all(
            "invoice_lines", "invoice_id = ?", (invoice_id,))
        return invoice

    def list_invoices(self, client_id=None, job_id=None, status=None):
        rows = self.store.all("invoices", order="id")
        if client_id is not None:
            rows = [r for r in rows if r["client_id"] == client_id]
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        if status:
            d.require_choice(status, "status", d.INVOICE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def set_invoice_status(self, invoice_id, status,
                           record_payment=True, paid_on=None,
                           method="card"):
        """open -> paid records a linked payment (unless opted out);
        paid -> void removes that linked payment; paid never
        reopens; void is terminal."""
        d.require_choice(status, "status", d.INVOICE_STATUSES)
        with self.store.transaction():
            invoice = self._require("invoices", invoice_id, "invoice")
            current = invoice["status"]
            if current == status:
                return self.get_invoice(invoice_id)
            if current == "void":
                raise ConflictError(
                    "a void invoice cannot change status", "STATE")
            if current == "paid" and status == "open":
                raise ConflictError(
                    "a paid invoice cannot reopen; void it instead",
                    "STATE")
            if status == "paid" and record_payment:
                # Record only what is still owed on the job, so a
                # deposit already held is never collected twice.
                amount = invoice["total_cents"]
                if invoice["job_id"] is not None:
                    job = self.get_job(invoice["job_id"])
                    balance = self._job_totals(job)["balance_cents"]
                    amount = min(amount, max(0, balance))
                if amount > 0:
                    self.store.insert("payments", {
                        "job_id": invoice["job_id"],
                        "client_id": invoice["client_id"],
                        "label": "payment",
                        "amount_cents": amount,
                        "due_on": invoice["due_on"],
                        "paid_on": d.date_str(paid_on, "paid_on",
                                              required=False)
                        or self.today().isoformat(),
                        "method": d.require_choice(
                            method, "method", d.PAYMENT_METHODS),
                        "invoice_id": invoice_id,
                        "notes": f"Invoice {invoice['number']}",
                        "created_at": self._stamp()})
            if status == "void" and current == "paid":
                linked = self.store.all(
                    "payments", "invoice_id = ?", (invoice_id,))
                if invoice["job_id"] is not None and linked:
                    job = self.get_job(invoice["job_id"])
                    totals = self._job_totals(job)
                    held_after = totals["paid_cents"] - sum(
                        p["amount_cents"] for p in linked
                        if p["paid_on"]) - totals["refunded_cents"]
                    if held_after < 0:
                        raise ConflictError(
                            "cannot void: refunds were already paid "
                            "against this invoice's payment",
                            "STATE")
                for payment in linked:
                    self.store.delete("payments", payment["id"])
            self.store.update("invoices", invoice_id,
                              {"status": status})
        return self.get_invoice(invoice_id)

    # -- inventory ----------------------------------------------------
    def add_item(self, sku, name, category="notions", unit="piece",
                 quantity_milli=0, reorder_milli=0, cost_cents=0,
                 supplier="", notes=""):
        values = {
            "sku": d.validate_tag(sku, "sku"),
            "name": d.require_text(name, "name", 200),
            "category": d.require_choice(
                category, "category", d.INVENTORY_CATEGORIES),
            "unit": d.require_choice(unit, "unit",
                                     d.INVENTORY_UNITS),
            "quantity_milli": d.require_int(
                quantity_milli, "quantity_milli", 0, d.MAX_QTY_MILLI),
            "reorder_milli": d.require_int(
                reorder_milli, "reorder_milli", 0, d.MAX_QTY_MILLI),
            "cost_cents": d.require_money(cost_cents, "cost_cents"),
            "supplier": d.optional_text(supplier, "supplier", 200),
            "notes": d.optional_text(notes, "notes"),
            "active": 1, "created_at": self._stamp(),
        }
        with self.store.transaction():
            if self.store.find("inventory_items", "sku",
                               values["sku"]) \
                    or values["sku"] in self._retired("retired_skus"):
                raise ConflictError(
                    f"sku {values['sku']} was already used; skus "
                    f"are never reused", "DUPLICATE")
            row_id = self.store.insert("inventory_items", values)
            if values["quantity_milli"]:
                self.store.insert("inventory_moves", {
                    "item_id": row_id, "job_id": None,
                    "kind": "restock",
                    "quantity_milli": values["quantity_milli"],
                    "balance_after_milli": values["quantity_milli"],
                    "moved_on": self.today().isoformat(),
                    "notes": "Opening stock",
                    "created_at": self._stamp()})
        return self.get_item(row_id)

    def update_item(self, item_id, **changes):
        # Stock level changes go through moves, never direct edits.
        allowed = ("name", "category", "unit", "reorder_milli",
                   "cost_cents", "supplier", "notes", "active")
        self._reject_unknown(changes, allowed, "item")
        cleaned = {}
        if "name" in changes:
            cleaned["name"] = d.require_text(changes["name"], "name",
                                             200)
        if "category" in changes:
            cleaned["category"] = d.require_choice(
                changes["category"], "category",
                d.INVENTORY_CATEGORIES)
        if "unit" in changes:
            cleaned["unit"] = d.require_choice(
                changes["unit"], "unit", d.INVENTORY_UNITS)
        if "reorder_milli" in changes:
            cleaned["reorder_milli"] = d.require_int(
                changes["reorder_milli"], "reorder_milli", 0,
                d.MAX_QTY_MILLI)
        if "cost_cents" in changes:
            cleaned["cost_cents"] = d.require_money(
                changes["cost_cents"], "cost_cents")
        if "supplier" in changes:
            cleaned["supplier"] = d.optional_text(
                changes["supplier"], "supplier", 200)
        if "notes" in changes:
            cleaned["notes"] = d.optional_text(changes["notes"],
                                               "notes")
        if "active" in changes:
            cleaned["active"] = 1 if changes["active"] else 0
        with self.store.transaction():
            self.get_item(item_id)
            self.store.update("inventory_items", item_id, cleaned)
        return self.get_item(item_id)

    def deactivate_item(self, item_id):
        return self.update_item(item_id, active=False)

    def delete_item(self, item_id):
        with self.store.transaction():
            item = self.get_item(item_id)
            if self.store.all("inventory_moves", "item_id = ?",
                              (item_id,)):
                raise ConflictError(
                    "item has stock moves; deactivate instead",
                    "IN_USE")
            self._retire("retired_skus", item["sku"])
            self.store.delete("inventory_items", item_id)
        return {"deleted": item_id}

    def list_items(self, include_inactive=False, category=None,
                   low_stock_only=False):
        rows = self.store.all("inventory_items", order="sku")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        if category:
            d.require_choice(category, "category",
                             d.INVENTORY_CATEGORIES)
            rows = [r for r in rows if r["category"] == category]
        for row in rows:
            row["low_stock"] = bool(
                row["reorder_milli"]
                and row["quantity_milli"] <= row["reorder_milli"])
            row["quantity"] = d.format_quantity(row["quantity_milli"])
        if low_stock_only:
            rows = [r for r in rows if r["low_stock"]]
        return rows

    def low_stock_items(self):
        return self.list_items(low_stock_only=True)

    def move_stock(self, item_id, kind, quantity_milli, job_id=None,
                   moved_on="", notes=""):
        """Signed stock move. consumption/waste subtract;
        restock/return add; adjustment is signed as given.
        Stock can never go negative."""
        kind = d.require_choice(kind, "kind", d.MOVE_KINDS)
        quantity = d.require_int(quantity_milli, "quantity_milli",
                                 -d.MAX_QTY_MILLI, d.MAX_QTY_MILLI)
        if quantity == 0:
            raise ValidationError(
                "quantity_milli cannot be zero", "RANGE")
        if kind in ("consumption", "waste", "restock", "return") \
                and quantity < 0:
            raise ValidationError(
                f"{kind} quantity must be positive; the sign is "
                f"implied by the move kind", "RANGE")
        if kind in ("consumption", "waste"):
            delta = -quantity
        elif kind in ("restock", "return"):
            delta = quantity
        else:
            delta = quantity
        with self.store.transaction():
            item = self.get_item(item_id)
            self._require_active(item, "item")
            if job_id is not None:
                job = self.get_job(job_id)
                if kind in ("consumption", "waste") and \
                        job["status"] in d.TERMINAL_JOB_STATUSES:
                    raise ConflictError(
                        f"cannot consume stock against a "
                        f"{job['status']} job", "STATE")
            balance = item["quantity_milli"] + delta
            if balance < 0:
                raise ConflictError(
                    f"insufficient stock: {item['sku']} has "
                    f"{d.format_quantity(item['quantity_milli'])} "
                    f"{item['unit']}, move needs "
                    f"{d.format_quantity(abs(delta))}", "STOCK")
            if balance > d.MAX_QTY_MILLI:
                raise ValidationError("stock level too large", "QTY")
            move_id = self.store.insert("inventory_moves", {
                "item_id": item_id, "job_id": job_id, "kind": kind,
                "quantity_milli": delta,
                "balance_after_milli": balance,
                "moved_on": d.date_str(moved_on, "moved_on",
                                       required=False)
                or self.today().isoformat(),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            self.store.update("inventory_items", item_id,
                              {"quantity_milli": balance})
        return self._require("inventory_moves", move_id, "stock move")

    def consume_stock(self, item_id, quantity_milli, job_id=None,
                      **kwargs):
        return self.move_stock(item_id, "consumption",
                               quantity_milli, job_id=job_id,
                               **kwargs)

    def restock_item(self, item_id, quantity_milli, **kwargs):
        return self.move_stock(item_id, "restock", quantity_milli,
                               **kwargs)

    def list_moves(self, item_id=None, job_id=None):
        rows = self.store.all("inventory_moves", order="id")
        if item_id is not None:
            rows = [r for r in rows if r["item_id"] == item_id]
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    # -- assignments & piece-rate payroll -----------------------------
    def assign_tailor(self, job_id, tailor_id, stage="sewing",
                      piece_cents=None, notes=""):
        """Assign a stage to a tailor. Piece pay defaults to the
        tailor's piece_rate_bps share of the job total."""
        stage = d.require_choice(stage, "stage",
                                 d.OPEN_JOB_STATUSES + ("qc",))
        with self.store.transaction():
            job = self.get_job(job_id)
            self._require_job_editable(job, "assign tailors to")
            tailor = self.get_tailor(tailor_id)
            self._require_active(tailor, "tailor")
            for other in self.store.all(
                    "job_assignments", "job_id = ?", (job_id,)):
                if other["tailor_id"] == tailor_id and \
                        other["stage"] == stage and \
                        other["status"] in ("assigned", "in-progress"):
                    raise ConflictError(
                        "tailor already has this stage on this job",
                        "DUPLICATE")
            if piece_cents is None:
                totals = self._job_totals(job)
                piece = d.bps_of(totals["total_cents"],
                                 tailor["piece_rate_bps"])
            else:
                piece = d.require_money(piece_cents, "piece_cents")
            row_id = self.store.insert("job_assignments", {
                "job_id": job_id, "tailor_id": tailor_id,
                "stage": stage, "status": "assigned",
                "piece_cents": piece,
                "hourly_rate_cents": tailor["hourly_rate_cents"],
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
        return self._require("job_assignments", row_id, "assignment")

    def update_assignment(self, assignment_id, **changes):
        allowed = ("status", "piece_cents", "hours_x100", "notes")
        self._reject_unknown(changes, allowed, "assignment")
        with self.store.transaction():
            assignment = self._require(
                "job_assignments", assignment_id, "assignment")
            if assignment["paid_on"]:
                raise ConflictError(
                    "paid assignments are history", "STATE")
            if assignment["status"] == "cancelled" and \
                    set(changes) & {"status", "piece_cents",
                                    "hours_x100"}:
                raise ConflictError(
                    "a cancelled assignment is final", "STATE")
            job = self.get_job(assignment["job_id"])
            if job["status"] in ("cancelled", "disposed") and \
                    changes.get("status") not in (None, "cancelled"):
                raise ConflictError(
                    f"cannot work an assignment on a "
                    f"{job['status']} job", "STATE")
            cleaned = {}
            if "status" in changes:
                status = d.require_choice(
                    changes["status"], "status", d.ASSIGNMENT_STATUSES)
                cleaned["status"] = status
                if status == "done" and \
                        not assignment["completed_on"]:
                    cleaned["completed_on"] = \
                        self.today().isoformat()
                    # Snapshot the hourly rate at completion so
                    # later rate changes never reprice history.
                    tailor = self.get_tailor(
                        assignment["tailor_id"])
                    cleaned["hourly_rate_cents"] = \
                        tailor["hourly_rate_cents"]
                if status != "done":
                    cleaned["completed_on"] = ""
            if "piece_cents" in changes:
                cleaned["piece_cents"] = d.require_money(
                    changes["piece_cents"], "piece_cents")
            if "hours_x100" in changes:
                cleaned["hours_x100"] = d.require_int(
                    changes["hours_x100"], "hours_x100", 0, 100000)
            if "notes" in changes:
                cleaned["notes"] = d.optional_text(changes["notes"],
                                                   "notes")
            self.store.update("job_assignments", assignment_id,
                              cleaned)
        return self._require("job_assignments", assignment_id,
                             "assignment")

    def complete_assignment(self, assignment_id, hours_x100=None):
        changes = {"status": "done"}
        if hours_x100 is not None:
            changes["hours_x100"] = hours_x100
        return self.update_assignment(assignment_id, **changes)

    def delete_assignment(self, assignment_id):
        with self.store.transaction():
            assignment = self._require(
                "job_assignments", assignment_id, "assignment")
            if assignment["paid_on"]:
                raise ConflictError(
                    "paid assignments are history", "STATE")
            self.store.delete("job_assignments", assignment_id)
        return {"deleted": assignment_id}

    def list_assignments(self, job_id=None, tailor_id=None,
                         status=None):
        rows = self.store.all("job_assignments", order="id")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        if tailor_id is not None:
            rows = [r for r in rows if r["tailor_id"] == tailor_id]
        if status:
            d.require_choice(status, "status",
                             d.ASSIGNMENT_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def payroll(self, tailor_id=None, unpaid_only=False):
        """Piece pay + hourly pay for done assignments. Cancelled
        jobs never pay out."""
        rows = {}
        for assignment in self.store.all("job_assignments"):
            if assignment["status"] != "done":
                continue
            job = self.store.get("jobs", assignment["job_id"])
            if job and job["status"] == "cancelled":
                continue
            if tailor_id is not None and \
                    assignment["tailor_id"] != tailor_id:
                continue
            if unpaid_only and assignment["paid_on"]:
                continue
            tailor = self.store.get("tailors",
                                    assignment["tailor_id"])
            rate = assignment.get("hourly_rate_cents")
            if rate is None:
                rate = tailor["hourly_rate_cents"] if tailor else 0
            hourly = d.div_round_half_up(
                assignment["hours_x100"] * rate, 100)
            entry = rows.setdefault(assignment["tailor_id"], {
                "tailor_id": assignment["tailor_id"],
                "tailor": tailor["name"] if tailor else "?",
                "assignments": 0, "hours_x100": 0,
                "piece_cents": 0, "hourly_cents": 0,
                "total_cents": 0, "unpaid_cents": 0})
            entry["assignments"] += 1
            entry["hours_x100"] += assignment["hours_x100"]
            entry["piece_cents"] += assignment["piece_cents"]
            entry["hourly_cents"] += hourly
            entry["total_cents"] += assignment["piece_cents"] + hourly
            if not assignment["paid_on"]:
                entry["unpaid_cents"] += \
                    assignment["piece_cents"] + hourly
        return sorted(rows.values(), key=lambda r: r["tailor"])

    def mark_payroll_paid(self, tailor_id, paid_on=None):
        when = d.date_str(paid_on, "paid_on", required=False) \
            or self.today().isoformat()
        with self.store.transaction():
            self.get_tailor(tailor_id)
            count = 0
            for assignment in self.store.all(
                    "job_assignments", "tailor_id = ?", (tailor_id,)):
                if assignment["status"] == "done" and \
                        not assignment["paid_on"]:
                    job = self.store.get("jobs",
                                         assignment["job_id"])
                    if job and job["status"] == "cancelled":
                        continue
                    self.store.update(
                        "job_assignments", assignment["id"],
                        {"paid_on": when})
                    count += 1
        return {"tailor_id": tailor_id, "marked_paid": count,
                "paid_on": when}

    # -- expenses -----------------------------------------------------
    def add_expense(self, category, amount_cents, description="",
                    spent_on="", vendor="", notes=""):
        values = {
            "category": d.require_choice(
                category, "category", d.EXPENSE_CATEGORIES),
            "description": d.optional_text(description,
                                           "description"),
            "amount_cents": d.require_money(
                amount_cents, "amount_cents", minimum=1),
            "spent_on": d.date_str(spent_on, "spent_on",
                                   required=False)
            or self.today().isoformat(),
            "vendor": d.optional_text(vendor, "vendor", 200),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("expenses", values)
        return self._require("expenses", row_id, "expense")

    def update_expense(self, expense_id, **changes):
        allowed = ("category", "description", "amount_cents",
                   "spent_on", "vendor", "notes")
        self._reject_unknown(changes, allowed, "expense")
        cleaned = {}
        if "category" in changes:
            cleaned["category"] = d.require_choice(
                changes["category"], "category",
                d.EXPENSE_CATEGORIES)
        if "amount_cents" in changes:
            cleaned["amount_cents"] = d.require_money(
                changes["amount_cents"], "amount_cents", minimum=1)
        if "spent_on" in changes:
            cleaned["spent_on"] = d.date_str(changes["spent_on"],
                                             "spent_on")
        for field in ("description", "vendor", "notes"):
            if field in changes:
                cleaned[field] = d.optional_text(changes[field], field)
        with self.store.transaction():
            self._require("expenses", expense_id, "expense")
            self.store.update("expenses", expense_id, cleaned)
        return self._require("expenses", expense_id, "expense")

    def delete_expense(self, expense_id):
        with self.store.transaction():
            self._require("expenses", expense_id, "expense")
            self.store.delete("expenses", expense_id)
        return {"deleted": expense_id}

    def list_expenses(self, category=None, month=None):
        rows = self.store.all("expenses", order="spent_on, id")
        if category:
            d.require_choice(category, "category",
                             d.EXPENSE_CATEGORIES)
            rows = [r for r in rows if r["category"] == category]
        if month:
            rows = [r for r in rows
                    if r["spent_on"].startswith(str(month))]
        return rows

    # -- damage claims --------------------------------------------------
    def open_claim(self, garment_id, claimed_cents, job_id=None,
                   claim_type="damage", description="",
                   opened_on="", notes=""):
        garment = self.get_garment(garment_id)
        values = {
            "job_id": job_id, "garment_id": garment_id,
            "client_id": garment["client_id"],
            "claim_type": d.require_choice(
                claim_type, "claim_type", d.CLAIM_TYPES),
            "status": "open",
            "claimed_cents": d.require_money(
                claimed_cents, "claimed_cents", minimum=1),
            "settled_cents": 0,
            "opened_on": d.date_str(opened_on, "opened_on",
                                    required=False)
            or self.today().isoformat(),
            "description": d.optional_text(description,
                                           "description"),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            if job_id is not None:
                job = self.get_job(job_id)
                if job["garment_id"] != garment_id:
                    raise ConflictError(
                        "job is for a different garment", "OWNER")
            row_id = self.store.insert("damage_claims", values)
        return self._require("damage_claims", row_id, "claim")

    def update_claim(self, claim_id, **changes):
        allowed = ("status", "settled_cents", "description",
                   "notes", "claim_type")
        self._reject_unknown(changes, allowed, "claim")
        with self.store.transaction():
            claim = self._require("damage_claims", claim_id, "claim")
            if claim["status"] in ("settled", "rejected"):
                raise ConflictError(
                    f"a {claim['status']} claim is closed and "
                    f"immutable", "STATE")
            cleaned = {}
            status = changes.get("status", claim["status"])
            d.require_choice(status, "status", d.CLAIM_STATUSES)
            settled = changes.get("settled_cents",
                                  claim["settled_cents"])
            settled = d.require_money(settled, "settled_cents")
            if settled > claim["claimed_cents"]:
                raise ValidationError(
                    "settled amount cannot exceed the claimed "
                    "amount", "RANGE")
            if status == "settled":
                cleaned["resolved_on"] = self.today().isoformat()
                if settled == 0:
                    raise ValidationError(
                        "settled_cents must be more than zero to "
                        "settle a claim (use rejected for a zero "
                        "settlement)", "REQUIRED")
            if status == "rejected":
                cleaned["resolved_on"] = self.today().isoformat()
                settled = 0
            cleaned["status"] = status
            cleaned["settled_cents"] = settled
            if "description" in changes:
                cleaned["description"] = d.optional_text(
                    changes["description"], "description")
            if "notes" in changes:
                cleaned["notes"] = d.optional_text(changes["notes"],
                                                   "notes")
            if "claim_type" in changes:
                cleaned["claim_type"] = d.require_choice(
                    changes["claim_type"], "claim_type",
                    d.CLAIM_TYPES)
            self.store.update("damage_claims", claim_id, cleaned)
        return self._require("damage_claims", claim_id, "claim")

    def settle_claim(self, claim_id, settled_cents,
                     record_payment=False, method="bank-transfer"):
        """Settle and optionally record the payout as a refund-style
        payment against the job (money handed to the client)."""
        with self.store.transaction():
            claim = self.update_claim(
                claim_id, status="settled",
                settled_cents=settled_cents)
            payment = None
            if record_payment and settled_cents:
                payment_id = self.store.insert("payments", {
                    "job_id": claim["job_id"],
                    "client_id": claim["client_id"],
                    "label": "damage-settlement",
                    "amount_cents": settled_cents,
                    "due_on": "", "paid_on": self.today().isoformat(),
                    "method": d.require_choice(
                        method, "method", d.PAYMENT_METHODS),
                    "notes": f"Damage claim {claim_id} settlement",
                    "created_at": self._stamp()})
                payment = self._require("payments", payment_id,
                                        "payment")
        result = dict(claim)
        result["payment"] = payment
        return result

    def delete_claim(self, claim_id):
        with self.store.transaction():
            claim = self._require("damage_claims", claim_id, "claim")
            if claim["status"] in ("settled", "rejected",
                                    "approved"):
                raise ConflictError(
                    "closed/approved claims are kept for audit",
                    "STATE")
            self.store.delete("damage_claims", claim_id)
        return {"deleted": claim_id}

    def list_claims(self, status=None, client_id=None):
        rows = self.store.all("damage_claims", order="id")
        if status:
            d.require_choice(status, "status", d.CLAIM_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if client_id is not None:
            rows = [r for r in rows if r["client_id"] == client_id]
        return rows
