"""SpaDesk Pro service layer: every business operation.

Every mutation runs inside one ``BEGIN IMMEDIATE`` transaction and
performs its validation reads inside that transaction, so concurrent
terminals cannot double-book a room/therapist, spend the last credit
twice, oversell stock, over-redeem a gift card, or overpay an invoice.

Key policies (also documented in README.md):
- Prices are net of tax; invoices add VAT (``tax_rate_bps``).
- Package credits are reserved (consumed) at booking time, earliest
  expiring package first. Free/spa/excused cancellation refunds them;
  late cancellation and no-show forfeit them.
- A credit-paid appointment invoices only its add-ons; the package
  sale was already invoiced when the package was bought.
- Gift cards are a liability, not revenue: issuing one creates no
  invoice; revenue is recognized on the invoice it later pays.
- Cancellation settlement: the original invoice is voided, money paid
  is refunded (gift-card money back to the card first), minus any
  late/no-show fee, which is invoiced separately.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


def _loads(text, default):
    try:
        value = json.loads(text) if text else default
    except (ValueError, TypeError):
        return default
    return value if isinstance(value, type(default)) else default


class SpaService:
    def __init__(self, db_path="spadesk.db", clock=None):
        self.store = db_path if isinstance(db_path, Store) \
            else Store(db_path)
        self.clock = clock or datetime.now

    def close(self):
        self.store.close()

    # ------------------------------------------------------------ helpers
    def _now(self, now=None):
        if now is None:
            return self.clock().replace(microsecond=0)
        return d.parse_datetime(now, "now")

    def _settings(self, conn):
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        settings = dict(d.DEFAULT_SETTINGS)
        settings.update({r["key"]: r["value"] for r in rows})
        return settings

    def _setting_int(self, conn, key):
        value = self._settings(conn)[key]
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValidationError(
                f"Setting {key}={value!r} is not an integer; "
                "fix it in settings.")
        if key in d.SETTING_RANGES:
            low, high = d.SETTING_RANGES[key]
            if not low <= number <= high:
                raise ValidationError(
                    f"Setting {key}={number} is out of range "
                    f"({low}-{high}); fix it in settings.")
        return number

    def get_settings(self):
        with self.store.read() as conn:
            return self._settings(conn)

    def set_settings(self, updates, now=None):
        if not isinstance(updates, dict) or not updates:
            raise ValidationError("settings updates must be an object.")
        with self.store.transaction() as conn:
            for key, value in updates.items():
                if key not in d.SETTINGS_KEYS:
                    raise ValidationError(f"Unknown setting {key!r}.")
                if key in d.SETTING_RANGES:
                    low, high = d.SETTING_RANGES[key]
                    if isinstance(value, str) and value.strip().lstrip(
                            "-").isdigit():
                        value = int(value)
                    d.require_int(value, key, minimum=low, maximum=high)
                    value = str(value)
                else:
                    value = d.require_text(value, key, required=False,
                                           max_len=200)
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value))
            return self._settings(conn)

    @staticmethod
    def _get(conn, table, row_id, label):
        d.require_positive_int(row_id, f"{label}_id")
        row = conn.execute(
            f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found.")
        return row

    # ------------------------------------------------------------- clients
    @staticmethod
    def _client_dict(row):
        out = dict(row)
        out["health_flags"] = _loads(out["health_flags"], [])
        out["allergies"] = _loads(out["allergies"], [])
        out["pregnant"] = bool(out["pregnant"])
        return out

    def add_client(self, name, email="", phone="", status="active",
                   health_flags=None, allergies=None, pregnant=False,
                   consent_signed_on="", consent_expires_on="",
                   emergency_name="", emergency_phone="", notes="",
                   now=None):
        now = self._now(now)
        name = d.require_text(name, "name")
        email = d.require_email(email)
        phone = d.require_text(phone, "phone", required=False)
        d.require_choice(status, d.CLIENT_STATUSES, "status")
        flags = d.validate_health_flags(health_flags)
        allergy_list = d.validate_tokens(allergies, "allergies")
        pregnant = d.require_bool(pregnant, "pregnant")
        signed = d.parse_date(consent_signed_on, "consent_signed_on",
                              required=False)
        expires = d.parse_date(consent_expires_on, "consent_expires_on",
                               required=False)
        if expires and not signed:
            raise ValidationError(
                "consent_expires_on requires consent_signed_on.")
        if signed and expires and expires < signed:
            raise ValidationError(
                "consent_expires_on must not precede consent_signed_on.")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO clients(name, email, phone, status, "
                "health_flags, allergies, pregnant, consent_signed_on, "
                "consent_expires_on, emergency_name, emergency_phone, "
                "notes, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (name, email, phone, status, json.dumps(flags),
                 json.dumps(allergy_list), int(pregnant),
                 d.fmt_date(signed), d.fmt_date(expires),
                 d.require_text(emergency_name, "emergency_name",
                                required=False),
                 d.require_text(emergency_phone, "emergency_phone",
                                required=False),
                 d.require_text(notes, "notes", required=False,
                                max_len=2000),
                 d.fmt_dt(now)))
            return self._client_dict(
                self._get(conn, "clients", cur.lastrowid, "client"))

    def get_client(self, client_id):
        with self.store.read() as conn:
            return self._client_dict(
                self._get(conn, "clients", client_id, "client"))

    def list_clients(self, status=None):
        with self.store.read() as conn:
            if status is not None:
                d.require_choice(status, d.CLIENT_STATUSES, "status")
                rows = conn.execute(
                    "SELECT * FROM clients WHERE status=? ORDER BY name",
                    (status,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM clients ORDER BY name").fetchall()
            return [self._client_dict(r) for r in rows]

    def update_client(self, client_id, now=None, **fields):
        allowed = {"name", "email", "phone", "status", "health_flags",
                   "allergies", "pregnant", "consent_signed_on",
                   "consent_expires_on", "emergency_name",
                   "emergency_phone", "notes"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown client fields: {', '.join(sorted(unknown))}.")
        if not fields:
            raise ValidationError("No client fields to update.")
        with self.store.transaction() as conn:
            current = self._client_dict(
                self._get(conn, "clients", client_id, "client"))
            merged = {**current, **fields}
            # Re-validate the merged record through add_client rules.
            name = d.require_text(merged["name"], "name")
            email = d.require_email(merged["email"])
            d.require_choice(merged["status"], d.CLIENT_STATUSES,
                             "status")
            flags = d.validate_health_flags(merged["health_flags"])
            allergy_list = d.validate_tokens(merged["allergies"],
                                             "allergies")
            pregnant = d.require_bool(merged["pregnant"], "pregnant")
            signed = d.parse_date(merged["consent_signed_on"],
                                  "consent_signed_on", required=False)
            expires = d.parse_date(merged["consent_expires_on"],
                                   "consent_expires_on", required=False)
            if expires and not signed:
                raise ValidationError(
                    "consent_expires_on requires consent_signed_on.")
            if signed and expires and expires < signed:
                raise ValidationError(
                    "consent_expires_on must not precede "
                    "consent_signed_on.")
            conn.execute(
                "UPDATE clients SET name=?, email=?, phone=?, status=?, "
                "health_flags=?, allergies=?, pregnant=?, "
                "consent_signed_on=?, consent_expires_on=?, "
                "emergency_name=?, emergency_phone=?, notes=? "
                "WHERE id=?",
                (name, email,
                 d.require_text(merged["phone"], "phone", required=False),
                 merged["status"], json.dumps(flags),
                 json.dumps(allergy_list), int(pregnant),
                 d.fmt_date(signed), d.fmt_date(expires),
                 d.require_text(merged["emergency_name"],
                                "emergency_name", required=False),
                 d.require_text(merged["emergency_phone"],
                                "emergency_phone", required=False),
                 d.require_text(merged["notes"], "notes",
                                required=False, max_len=2000),
                 client_id))
            return self._client_dict(
                self._get(conn, "clients", client_id, "client"))

    # ---------------------------------------------------------- therapists
    def _therapist_dict(self, conn, row):
        out = dict(row)
        out["availability"] = _loads(out["availability"], {})
        out["specialties"] = [r[0] for r in conn.execute(
            "SELECT specialty FROM therapist_specialties "
            "WHERE therapist_id=? ORDER BY specialty", (row["id"],))]
        out["certifications"] = [dict(r) for r in conn.execute(
            "SELECT * FROM therapist_certs WHERE therapist_id=? "
            "ORDER BY name", (row["id"],))]
        return out

    def add_therapist(self, name, specialties=None, email="", phone="",
                      status="active", availability=None,
                      per_treatment_fee_cents=0, revenue_share_bps=0,
                      notes="", now=None):
        now = self._now(now)
        name = d.require_text(name, "name")
        email = d.require_email(email)
        d.require_choice(status, d.THERAPIST_STATUSES, "status")
        specs = d.validate_specialties(specialties)
        avail = d.validate_availability(availability)
        d.require_nonnegative_int(per_treatment_fee_cents,
                                  "per_treatment_fee_cents")
        d.require_int(revenue_share_bps, "revenue_share_bps",
                      minimum=0, maximum=10000)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO therapists(name, email, phone, status, "
                "availability, per_treatment_fee_cents, "
                "revenue_share_bps, notes, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (name, email,
                 d.require_text(phone, "phone", required=False), status,
                 json.dumps(avail), per_treatment_fee_cents,
                 revenue_share_bps,
                 d.require_text(notes, "notes", required=False,
                                max_len=2000),
                 d.fmt_dt(now)))
            therapist_id = cur.lastrowid
            for spec in specs:
                conn.execute(
                    "INSERT INTO therapist_specialties"
                    "(therapist_id, specialty) VALUES (?, ?)",
                    (therapist_id, spec))
            return self._therapist_dict(
                conn, self._get(conn, "therapists", therapist_id,
                                "therapist"))

    def get_therapist(self, therapist_id):
        with self.store.read() as conn:
            return self._therapist_dict(
                conn, self._get(conn, "therapists", therapist_id,
                                "therapist"))

    def list_therapists(self, status=None):
        with self.store.read() as conn:
            if status is not None:
                d.require_choice(status, d.THERAPIST_STATUSES, "status")
                rows = conn.execute(
                    "SELECT * FROM therapists WHERE status=? "
                    "ORDER BY name", (status,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM therapists ORDER BY name").fetchall()
            return [self._therapist_dict(conn, r) for r in rows]

    def update_therapist(self, therapist_id, now=None, **fields):
        allowed = {"name", "email", "phone", "status", "availability",
                   "per_treatment_fee_cents", "revenue_share_bps",
                   "specialties", "notes"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown therapist fields: {', '.join(sorted(unknown))}.")
        if not fields:
            raise ValidationError("No therapist fields to update.")
        with self.store.transaction() as conn:
            current = self._therapist_dict(
                conn, self._get(conn, "therapists", therapist_id,
                                "therapist"))
            merged = {**current, **fields}
            name = d.require_text(merged["name"], "name")
            email = d.require_email(merged["email"])
            d.require_choice(merged["status"], d.THERAPIST_STATUSES,
                             "status")
            avail = d.validate_availability(merged["availability"])
            specs = d.validate_specialties(merged["specialties"])
            d.require_nonnegative_int(merged["per_treatment_fee_cents"],
                                      "per_treatment_fee_cents")
            d.require_int(merged["revenue_share_bps"],
                          "revenue_share_bps", minimum=0, maximum=10000)
            conn.execute(
                "UPDATE therapists SET name=?, email=?, phone=?, "
                "status=?, availability=?, per_treatment_fee_cents=?, "
                "revenue_share_bps=?, notes=? WHERE id=?",
                (name, email,
                 d.require_text(merged["phone"], "phone", required=False),
                 merged["status"], json.dumps(avail),
                 merged["per_treatment_fee_cents"],
                 merged["revenue_share_bps"],
                 d.require_text(merged["notes"], "notes",
                                required=False, max_len=2000),
                 therapist_id))
            conn.execute(
                "DELETE FROM therapist_specialties WHERE therapist_id=?",
                (therapist_id,))
            for spec in specs:
                conn.execute(
                    "INSERT INTO therapist_specialties"
                    "(therapist_id, specialty) VALUES (?, ?)",
                    (therapist_id, spec))
            return self._therapist_dict(
                conn, self._get(conn, "therapists", therapist_id,
                                "therapist"))

    def add_certification(self, therapist_id, name, issued_on="",
                          expires_on="", cert_type="", now=None):
        name = d.require_text(name, "name")
        cert_type = d.require_text(cert_type, "cert_type",
                                   required=False)
        issued = d.parse_date(issued_on, "issued_on", required=False)
        expires = d.parse_date(expires_on, "expires_on", required=False)
        if issued and expires and expires < issued:
            raise ValidationError(
                "expires_on must not precede issued_on.")
        with self.store.transaction() as conn:
            self._get(conn, "therapists", therapist_id, "therapist")
            cur = conn.execute(
                "INSERT INTO therapist_certs(therapist_id, name, "
                "cert_type, issued_on, expires_on) VALUES (?,?,?,?,?)",
                (therapist_id, name, cert_type, d.fmt_date(issued),
                 d.fmt_date(expires)))
            row = conn.execute(
                "SELECT * FROM therapist_certs WHERE id=?",
                (cur.lastrowid,)).fetchone()
            return dict(row)

    # --------------------------------------------------------------- rooms
    @staticmethod
    def _room_dict(row):
        out = dict(row)
        out["active"] = bool(out["active"])
        return out

    def add_room(self, name, room_type, capacity=1, active=True,
                 now=None):
        now = self._now(now)
        name = d.require_text(name, "name")
        d.require_choice(room_type, d.ROOM_TYPES, "room_type")
        d.require_int(capacity, "capacity", minimum=1, maximum=100)
        if room_type == "couples" and capacity < 2:
            raise ValidationError(
                "A couples room must have capacity at least 2.")
        active = d.require_bool(active, "active")
        with self.store.transaction() as conn:
            if conn.execute("SELECT 1 FROM rooms WHERE name=?",
                            (name,)).fetchone():
                raise ConflictError(f"Room {name!r} already exists.")
            cur = conn.execute(
                "INSERT INTO rooms(name, room_type, capacity, active, "
                "created_at) VALUES (?,?,?,?,?)",
                (name, room_type, capacity, int(active), d.fmt_dt(now)))
            return self._room_dict(
                self._get(conn, "rooms", cur.lastrowid, "room"))

    def list_rooms(self, active_only=False):
        with self.store.read() as conn:
            sql = "SELECT * FROM rooms"
            if active_only:
                sql += " WHERE active=1"
            rows = conn.execute(sql + " ORDER BY name").fetchall()
            return [self._room_dict(r) for r in rows]

    def set_room_active(self, room_id, active):
        active = d.require_bool(active, "active")
        with self.store.transaction() as conn:
            self._get(conn, "rooms", room_id, "room")
            conn.execute("UPDATE rooms SET active=? WHERE id=?",
                         (int(active), room_id))
            return self._room_dict(
                self._get(conn, "rooms", room_id, "room"))

    # ------------------------------------------------------------ services
    @staticmethod
    def _service_dict(row):
        out = dict(row)
        out["contraindicated_flags"] = _loads(
            out["contraindicated_flags"], [])
        for key in ("is_couples", "is_prenatal", "is_heat",
                    "is_deep_pressure", "active"):
            out[key] = bool(out[key])
        return out

    def add_service(self, name, duration_minutes, price_cents,
                    buffer_minutes=0, credit_cost=1,
                    required_specialty="", required_certification="",
                    room_type="", contraindicated_flags=None,
                    is_couples=False, is_prenatal=False, is_heat=False,
                    is_deep_pressure=False, active=True, now=None):
        now = self._now(now)
        name = d.require_text(name, "name")
        d.require_int(duration_minutes, "duration_minutes",
                      minimum=5, maximum=12 * 60)
        d.require_int(buffer_minutes, "buffer_minutes",
                      minimum=0, maximum=240)
        d.require_nonnegative_int(price_cents, "price_cents")
        d.require_int(credit_cost, "credit_cost", minimum=1, maximum=100)
        if required_specialty:
            d.require_choice(required_specialty, d.SPECIALTIES,
                             "required_specialty")
        required_certification = d.require_text(
            required_certification, "required_certification",
            required=False)
        if room_type:
            d.require_choice(room_type, d.ROOM_TYPES, "room_type")
        flags = d.validate_health_flags(contraindicated_flags,
                                        "contraindicated_flags")
        is_couples = d.require_bool(is_couples, "is_couples")
        is_prenatal = d.require_bool(is_prenatal, "is_prenatal")
        is_heat = d.require_bool(is_heat, "is_heat")
        is_deep_pressure = d.require_bool(is_deep_pressure,
                                          "is_deep_pressure")
        active = d.require_bool(active, "active")
        if is_couples and room_type and room_type != "couples":
            raise ValidationError(
                "A couples service must use a couples room.")
        if is_couples:
            room_type = "couples"
        if room_type in ("sauna", "hammam"):
            # Heat by definition; never let a catalog omission
            # disable the heat contraindications.
            is_heat = True
        if is_prenatal and is_heat:
            raise ValidationError(
                "A prenatal service cannot be a heat treatment.")
        if is_prenatal and is_deep_pressure:
            raise ValidationError(
                "A prenatal service cannot be deep-pressure work.")
        with self.store.transaction() as conn:
            if conn.execute("SELECT 1 FROM services WHERE name=?",
                            (name,)).fetchone():
                raise ConflictError(f"Service {name!r} already exists.")
            cur = conn.execute(
                "INSERT INTO services(name, duration_minutes, "
                "buffer_minutes, price_cents, credit_cost, "
                "required_specialty, required_certification, room_type, "
                "contraindicated_flags, is_couples, is_prenatal, "
                "is_heat, is_deep_pressure, active, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (name, duration_minutes, buffer_minutes, price_cents,
                 credit_cost, required_specialty or "",
                 required_certification, room_type or "",
                 json.dumps(flags), int(is_couples), int(is_prenatal),
                 int(is_heat), int(is_deep_pressure), int(active),
                 d.fmt_dt(now)))
            return self._service_dict(
                self._get(conn, "services", cur.lastrowid, "service"))

    def list_services(self, active_only=False):
        with self.store.read() as conn:
            sql = "SELECT * FROM services"
            if active_only:
                sql += " WHERE active=1"
            rows = conn.execute(sql + " ORDER BY name").fetchall()
            return [self._service_dict(r) for r in rows]

    def set_service_active(self, service_id, active):
        active = d.require_bool(active, "active")
        with self.store.transaction() as conn:
            self._get(conn, "services", service_id, "service")
            conn.execute("UPDATE services SET active=? WHERE id=?",
                         (int(active), service_id))
            return self._service_dict(
                self._get(conn, "services", service_id, "service"))

    # -------------------------------------------------------------- add-ons
    @staticmethod
    def _addon_dict(row):
        out = dict(row)
        out["allergen_tags"] = _loads(out["allergen_tags"], [])
        out["active"] = bool(out["active"])
        return out

    def add_addon(self, name, price_cents, duration_minutes=0,
                  allergen_tags=None, active=True, now=None):
        now = self._now(now)
        name = d.require_text(name, "name")
        d.require_nonnegative_int(price_cents, "price_cents")
        d.require_int(duration_minutes, "duration_minutes",
                      minimum=0, maximum=240)
        tags = d.validate_tokens(allergen_tags, "allergen_tags")
        active = d.require_bool(active, "active")
        with self.store.transaction() as conn:
            if conn.execute("SELECT 1 FROM addons WHERE name=?",
                            (name,)).fetchone():
                raise ConflictError(f"Add-on {name!r} already exists.")
            cur = conn.execute(
                "INSERT INTO addons(name, duration_minutes, price_cents, "
                "allergen_tags, active, created_at) VALUES (?,?,?,?,?,?)",
                (name, duration_minutes, price_cents, json.dumps(tags),
                 int(active), d.fmt_dt(now)))
            return self._addon_dict(
                self._get(conn, "addons", cur.lastrowid, "addon"))

    def list_addons(self, active_only=False):
        with self.store.read() as conn:
            sql = "SELECT * FROM addons"
            if active_only:
                sql += " WHERE active=1"
            rows = conn.execute(sql + " ORDER BY name").fetchall()
            return [self._addon_dict(r) for r in rows]

    def set_addon_active(self, addon_id, active):
        active = d.require_bool(active, "active")
        with self.store.transaction() as conn:
            self._get(conn, "addons", addon_id, "addon")
            conn.execute("UPDATE addons SET active=? WHERE id=?",
                         (int(active), addon_id))
            return self._addon_dict(
                self._get(conn, "addons", addon_id, "addon"))

    # -------------------------------------------------------- package plans
    @staticmethod
    def _plan_dict(row):
        out = dict(row)
        out["active"] = bool(out["active"])
        out["intro_only"] = bool(out.get("intro_only", 0))
        return out

    def add_package_plan(self, name, credits, price_cents,
                         valid_days=365, freeze_allowance_days=0,
                         active=True, intro_only=False, now=None):
        now = self._now(now)
        name = d.require_text(name, "name")
        d.require_int(credits, "credits", minimum=1, maximum=10000)
        d.require_nonnegative_int(price_cents, "price_cents")
        d.require_int(valid_days, "valid_days", minimum=1, maximum=3650)
        d.require_int(freeze_allowance_days, "freeze_allowance_days",
                      minimum=0, maximum=3650)
        active = d.require_bool(active, "active")
        intro_only = d.require_bool(intro_only, "intro_only")
        with self.store.transaction() as conn:
            if conn.execute(
                    "SELECT 1 FROM package_plans WHERE name=?",
                    (name,)).fetchone():
                raise ConflictError(
                    f"Package plan {name!r} already exists.")
            cur = conn.execute(
                "INSERT INTO package_plans(name, credits, price_cents, "
                "valid_days, freeze_allowance_days, intro_only, "
                "active, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (name, credits, price_cents, valid_days,
                 freeze_allowance_days, int(intro_only), int(active),
                 d.fmt_dt(now)))
            return self._plan_dict(self._get(
                conn, "package_plans", cur.lastrowid, "package plan"))

    def list_package_plans(self, active_only=False):
        with self.store.read() as conn:
            sql = "SELECT * FROM package_plans"
            if active_only:
                sql += " WHERE active=1"
            rows = conn.execute(sql + " ORDER BY name").fetchall()
            return [self._plan_dict(r) for r in rows]

    def set_package_plan_active(self, plan_id, active):
        active = d.require_bool(active, "active")
        with self.store.transaction() as conn:
            self._get(conn, "package_plans", plan_id, "package plan")
            conn.execute(
                "UPDATE package_plans SET active=? WHERE id=?",
                (int(active), plan_id))
            return self._plan_dict(
                self._get(conn, "package_plans", plan_id,
                          "package plan"))

    # -------------------------------------------------------------- products
    @staticmethod
    def _product_dict(row):
        out = dict(row)
        out["active"] = bool(out["active"])
        out["low_stock"] = out["stock"] <= out["low_stock_threshold"]
        return out

    def add_product(self, sku, name, price_cents, stock=0,
                    low_stock_threshold=0, active=True, now=None):
        now = self._now(now)
        sku = d.require_text(sku, "sku", max_len=100)
        name = d.require_text(name, "name")
        d.require_nonnegative_int(price_cents, "price_cents")
        d.require_nonnegative_int(stock, "stock")
        d.require_nonnegative_int(low_stock_threshold,
                                  "low_stock_threshold")
        active = d.require_bool(active, "active")
        with self.store.transaction() as conn:
            if conn.execute("SELECT 1 FROM products WHERE sku=?",
                            (sku,)).fetchone():
                raise ConflictError(f"Product SKU {sku!r} already exists.")
            cur = conn.execute(
                "INSERT INTO products(sku, name, price_cents, stock, "
                "low_stock_threshold, active, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (sku, name, price_cents, stock, low_stock_threshold,
                 int(active), d.fmt_dt(now)))
            return self._product_dict(
                self._get(conn, "products", cur.lastrowid, "product"))

    def list_products(self, active_only=False, low_stock_only=False):
        with self.store.read() as conn:
            rows = conn.execute(
                "SELECT * FROM products ORDER BY name").fetchall()
            out = [self._product_dict(r) for r in rows]
            if active_only:
                out = [p for p in out if p["active"]]
            if low_stock_only:
                out = [p for p in out if p["low_stock"]]
            return out

    def adjust_stock(self, product_id, delta, now=None):
        d.require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta must not be zero.")
        with self.store.transaction() as conn:
            row = self._get(conn, "products", product_id, "product")
            new_stock = row["stock"] + delta
            if new_stock < 0:
                raise ConflictError(
                    "Stock cannot go below zero "
                    f"(have {row['stock']}, delta {delta}).")
            conn.execute("UPDATE products SET stock=? WHERE id=?",
                         (new_stock, product_id))
            return self._product_dict(
                self._get(conn, "products", product_id, "product"))

    def update_product(self, product_id, price_cents=None,
                       low_stock_threshold=None, active=None):
        with self.store.transaction() as conn:
            row = self._get(conn, "products", product_id, "product")
            price = row["price_cents"] if price_cents is None \
                else d.require_nonnegative_int(price_cents, "price_cents")
            threshold = row["low_stock_threshold"] \
                if low_stock_threshold is None else \
                d.require_nonnegative_int(low_stock_threshold,
                                          "low_stock_threshold")
            is_active = bool(row["active"]) if active is None \
                else d.require_bool(active, "active")
            conn.execute(
                "UPDATE products SET price_cents=?, "
                "low_stock_threshold=?, active=? WHERE id=?",
                (price, threshold, int(is_active), product_id))
            return self._product_dict(
                self._get(conn, "products", product_id, "product"))

    # -------------------------------------------------------------- invoices
    def _invoice_dict(self, conn, row):
        out = dict(row)
        out["lines"] = [dict(r) for r in conn.execute(
            "SELECT * FROM invoice_lines WHERE invoice_id=? ORDER BY id",
            (row["id"],))]
        paid = self._invoice_paid(conn, row["id"])
        out["paid_cents"] = paid
        out["balance_cents"] = 0 if out["status"] in (
            "void", "written_off") else out["total_cents"] - paid
        return out

    @staticmethod
    def _invoice_paid(conn, invoice_id):
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN kind='payment' "
            "THEN amount_cents ELSE -amount_cents END), 0) "
            "FROM payments WHERE invoice_id=?", (invoice_id,)).fetchone()
        return row[0]

    def _refresh_invoice_status(self, conn, invoice_id):
        row = self._get(conn, "invoices", invoice_id, "invoice")
        if row["status"] in ("void", "written_off"):
            return row["status"]
        paid = self._invoice_paid(conn, invoice_id)
        if paid >= row["total_cents"]:
            status = "paid"
        elif paid > 0:
            status = "partial"
        else:
            status = "open"
        conn.execute("UPDATE invoices SET status=? WHERE id=?",
                     (status, invoice_id))
        return status

    def _create_invoice(self, conn, client_id, kind, ref_id, lines,
                        now, due_on="", note="", tax_rate_bps=None):
        """lines: [(description, qty, unit_net_cents), ...]"""
        d.require_choice(kind, d.INVOICE_KINDS, "kind")
        net = 0
        clean = []
        for description, qty, unit in lines:
            description = d.require_text(description, "description")
            d.require_positive_int(qty, "qty")
            d.require_nonnegative_int(unit, "unit_net_cents")
            clean.append((description, qty, unit))
            net += qty * unit
        rate = self._setting_int(conn, "tax_rate_bps") \
            if tax_rate_bps is None else d.require_int(
                tax_rate_bps, "tax_rate_bps", minimum=0, maximum=10000)
        tax = d.tax_cents(net, rate)
        total = net + tax
        if not due_on:
            due_on = d.fmt_date((now + timedelta(days=14)).date())
        else:
            due_on = d.fmt_date(d.parse_date(due_on, "due_on"))
        cur = conn.execute(
            "INSERT INTO invoices(client_id, kind, ref_id, net_cents, "
            "tax_cents, total_cents, tax_rate_bps, status, issued_at, "
            "due_on, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (client_id, kind, ref_id, net, tax, total, rate,
             "paid" if total == 0 else "open", d.fmt_dt(now), due_on,
             d.require_text(note, "note", required=False, max_len=2000),
             d.fmt_dt(now)))
        invoice_id = cur.lastrowid
        for description, qty, unit in clean:
            conn.execute(
                "INSERT INTO invoice_lines(invoice_id, description, "
                "qty, unit_net_cents, net_cents) VALUES (?,?,?,?,?)",
                (invoice_id, description, qty, unit, qty * unit))
        return self._invoice_dict(
            conn, self._get(conn, "invoices", invoice_id, "invoice"))

    def create_invoice(self, client_id, lines, kind="other", ref_id=None,
                       due_on="", note="", now=None):
        now = self._now(now)
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError(
                "lines must be a non-empty list of "
                "{description, qty, unit_net_cents} objects or "
                "(description, qty, unit_net_cents) triples.")
        normalized = []
        for line in lines:
            if isinstance(line, dict):
                unknown = set(line) - {"description", "qty",
                                       "unit_net_cents"}
                if unknown:
                    raise ValidationError(
                        "Unknown invoice line fields: "
                        f"{', '.join(sorted(map(str, unknown)))}.")
                normalized.append((line.get("description", ""),
                                   line.get("qty", 1),
                                   line.get("unit_net_cents", 0)))
            elif isinstance(line, (list, tuple)) and len(line) == 3:
                normalized.append(tuple(line))
            else:
                raise ValidationError(
                    "Each invoice line must be an object or a "
                    "(description, qty, unit_net_cents) triple.")
        with self.store.transaction() as conn:
            if client_id is not None:
                self._get(conn, "clients", client_id, "client")
            return self._create_invoice(conn, client_id, kind, ref_id,
                                        normalized, now, due_on, note)

    def get_invoice(self, invoice_id):
        with self.store.read() as conn:
            return self._invoice_dict(
                conn, self._get(conn, "invoices", invoice_id, "invoice"))

    def list_invoices(self, client_id=None, status=None, kind=None):
        with self.store.read() as conn:
            sql = "SELECT * FROM invoices WHERE 1=1"
            params = []
            if client_id is not None:
                sql += " AND client_id=?"
                params.append(client_id)
            if status is not None:
                d.require_choice(status, d.INVOICE_STATUSES, "status")
                sql += " AND status=?"
                params.append(status)
            if kind is not None:
                d.require_choice(kind, d.INVOICE_KINDS, "kind")
                sql += " AND kind=?"
                params.append(kind)
            rows = conn.execute(sql + " ORDER BY id", params).fetchall()
            return [self._invoice_dict(conn, r) for r in rows]

    def _gift_card_row(self, conn, code=None, gift_card_id=None):
        if gift_card_id is not None:
            return self._get(conn, "gift_cards", gift_card_id,
                             "gift card")
        code = d.require_text(code, "gift_card_code")
        row = conn.execute("SELECT * FROM gift_cards WHERE code=?",
                           (code,)).fetchone()
        if row is None:
            raise NotFoundError(f"gift card {code!r} not found.")
        return row

    def pay_invoice(self, invoice_id, amount_cents=None, method="cash",
                    gift_card_code=None, gift_card_id=None, note="",
                    now=None):
        now = self._now(now)
        d.require_choice(method, d.PAYMENT_METHODS, "method")
        if method == "gift_card" and not (gift_card_code
                                          or gift_card_id):
            raise ValidationError(
                "gift_card_code is required for gift-card payment.")
        if method != "gift_card" and (gift_card_code or gift_card_id):
            raise ValidationError(
                "A gift card can only be used with method='gift_card'.")
        with self.store.transaction() as conn:
            invoice = self._get(conn, "invoices", invoice_id, "invoice")
            if invoice["status"] in ("void", "written_off"):
                raise ConflictError(
                    f"Invoice {invoice_id} is {invoice['status']} and "
                    "cannot be paid.")
            balance = invoice["total_cents"] - self._invoice_paid(
                conn, invoice_id)
            if balance <= 0:
                raise ConflictError(
                    f"Invoice {invoice_id} is already fully paid.")
            if amount_cents is None:
                amount_cents = balance
            d.require_positive_int(amount_cents, "amount_cents")
            if amount_cents > balance:
                raise ConflictError(
                    f"Overpayment refused: balance is {balance} cents, "
                    f"payment is {amount_cents} cents.")
            card_id = None
            if method == "gift_card":
                card = self._gift_card_row(conn, gift_card_code,
                                           gift_card_id)
                card_id = card["id"]
                if card["status"] != "active":
                    raise ConflictError(
                        f"Gift card is {card['status']}, not active.")
                if card["expires_on"] and \
                        card["expires_on"] < d.fmt_date(now.date()):
                    raise ConflictError("Gift card has expired.")
                if card["balance_cents"] < amount_cents:
                    raise ConflictError(
                        "Gift card balance is "
                        f"{card['balance_cents']} cents, payment is "
                        f"{amount_cents} cents.")
                new_balance = card["balance_cents"] - amount_cents
                conn.execute(
                    "UPDATE gift_cards SET balance_cents=?, status=? "
                    "WHERE id=?",
                    (new_balance,
                     "depleted" if new_balance == 0 else "active",
                     card_id))
                conn.execute(
                    "INSERT INTO gift_card_ledger(gift_card_id, "
                    "delta_cents, kind, invoice_id, note, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (card_id, -amount_cents, "redeem", invoice_id,
                     "Redeemed against invoice", d.fmt_dt(now)))
            cur = conn.execute(
                "INSERT INTO payments(invoice_id, amount_cents, method, "
                "kind, gift_card_id, note, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (invoice_id, amount_cents, method, "payment", card_id,
                 d.require_text(note, "note", required=False),
                 d.fmt_dt(now)))
            self._refresh_invoice_status(conn, invoice_id)
            payment = dict(conn.execute(
                "SELECT * FROM payments WHERE id=?",
                (cur.lastrowid,)).fetchone())
            payment["invoice"] = self._invoice_dict(
                conn, self._get(conn, "invoices", invoice_id, "invoice"))
            return payment

    def refund_invoice(self, invoice_id, amount_cents=None,
                       method="cash", gift_card_code=None,
                       gift_card_id=None, note="", now=None):
        """Refund money actually paid, capped per payment method:
        a card payment is refunded to card, cash to cash, and so on.
        Gift-card refunds restore the card and are capped at what
        that card paid on this invoice. The one exception: money a
        since-cancelled gift card paid can be refunded in cash
        (the card can never hold it again), recorded with the
        card id for provenance."""
        now = self._now(now)
        d.require_choice(method, d.PAYMENT_METHODS, "method")
        with self.store.transaction() as conn:
            invoice = self._get(conn, "invoices", invoice_id, "invoice")
            if invoice["status"] in ("void", "written_off"):
                raise ConflictError(
                    f"Invoice {invoice_id} is {invoice['status']}; "
                    "refunds go through cancellation settlement.")
            rows = conn.execute(
                "SELECT * FROM payments WHERE invoice_id=? ORDER BY id",
                (invoice_id,)).fetchall()

            def signed(row):
                return row["amount_cents"] if row["kind"] == \
                    "payment" else -row["amount_cents"]

            card_id = None
            cancelled_net = {}
            if method == "gift_card":
                card = self._gift_card_row(conn, gift_card_code,
                                           gift_card_id)
                card_id = card["id"]
                if card["status"] == "cancelled":
                    raise ConflictError(
                        "That gift card is cancelled and cannot hold "
                        "a refund; refund in cash instead.")
                cap = sum(signed(r) for r in rows
                          if r["gift_card_id"] == card_id)
            else:
                if gift_card_code or gift_card_id:
                    raise ValidationError(
                        "Use method='gift_card' to refund to a card.")
                cap = sum(signed(r) for r in rows
                          if r["method"] == method
                          and (r["gift_card_id"] is None
                               or r["kind"] == "payment"))
                if method == "cash":
                    for r in rows:
                        if not r["gift_card_id"]:
                            continue
                        card = self._get(conn, "gift_cards",
                                         r["gift_card_id"],
                                         "gift card")
                        if card["status"] != "cancelled":
                            continue
                        if r["method"] == "gift_card" or \
                                r["kind"] == "refund":
                            cancelled_net[r["gift_card_id"]] = \
                                cancelled_net.get(
                                    r["gift_card_id"], 0) + signed(r)
                    cancelled_net = {k: v for k, v in
                                     cancelled_net.items() if v > 0}
                    cap += sum(cancelled_net.values())
            if cap <= 0:
                raise ConflictError(
                    "Nothing refundable by this method on this invoice.")
            if amount_cents is None:
                amount_cents = cap
            d.require_positive_int(amount_cents, "amount_cents")
            if amount_cents > cap:
                raise ConflictError(
                    f"Refund exceeds amount paid by this method "
                    f"({cap} cents).")
            note = d.require_text(note, "note", required=False)
            # Split the refund: same-method money first, then any
            # cancelled-gift-card money converted to cash.
            portions = []  # (amount, gift_card_id or None, note)
            if method == "gift_card":
                self._restore_gift_card(conn, card_id, amount_cents,
                                        invoice_id, now)
                portions.append((amount_cents, card_id, note))
            else:
                method_cap = cap - sum(cancelled_net.values())
                remaining = amount_cents
                take = min(remaining, max(method_cap, 0))
                if take > 0:
                    portions.append((take, None, note))
                    remaining -= take
                for cid in sorted(cancelled_net):
                    if remaining <= 0:
                        break
                    take = min(remaining, cancelled_net[cid])
                    portions.append((take, cid, note or
                                     "Cash refund of cancelled "
                                     "gift-card payment"))
                    remaining -= take
            refund_rows = []
            for amount, cid, portion_note in portions:
                cur = conn.execute(
                    "INSERT INTO payments(invoice_id, amount_cents, "
                    "method, kind, gift_card_id, note, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (invoice_id, amount, method, "refund", cid,
                     portion_note, d.fmt_dt(now)))
                refund_rows.append(dict(conn.execute(
                    "SELECT * FROM payments WHERE id=?",
                    (cur.lastrowid,)).fetchone()))
            self._refresh_invoice_status(conn, invoice_id)
            payment = dict(refund_rows[0])
            payment["amount_cents"] = amount_cents
            payment["refund_rows"] = refund_rows
            payment["invoice"] = self._invoice_dict(
                conn, self._get(conn, "invoices", invoice_id, "invoice"))
            return payment

    def _restore_gift_card(self, conn, card_id, amount_cents,
                           invoice_id, now):
        """Restore refunded money to a gift card, never above its
        initial value. An expired card is revived with a fresh
        365-day expiry so refunded money is spendable and visible
        in the liability report instead of stranded."""
        card = self._get(conn, "gift_cards", card_id, "gift card")
        if card["status"] == "cancelled":
            raise ConflictError(
                "Cannot restore money to a cancelled gift card.")
        new_balance = card["balance_cents"] + amount_cents
        if new_balance > card["initial_cents"]:
            raise ConflictError(
                "Restoring this refund would take the gift card "
                f"above its initial value ({card['initial_cents']} "
                "cents); refusing to create money.")
        expires_on = card["expires_on"]
        note = "Refund restored to gift card"
        if card["status"] == "expired" or (
                expires_on and expires_on < d.fmt_date(now.date())):
            expires_on = d.fmt_date(now.date() + timedelta(days=365))
            note = ("Refund restored to gift card; expiry extended "
                    f"to {expires_on}")
        conn.execute(
            "UPDATE gift_cards SET balance_cents=?, status='active', "
            "expires_on=? WHERE id=?",
            (new_balance, expires_on, card_id))
        conn.execute(
            "INSERT INTO gift_card_ledger(gift_card_id, delta_cents, "
            "kind, invoice_id, note, created_at) VALUES (?,?,?,?,?,?)",
            (card_id, amount_cents, "refund", invoice_id, note,
             d.fmt_dt(now)))

    def void_invoice(self, invoice_id, now=None):
        with self.store.transaction() as conn:
            invoice = self._get(conn, "invoices", invoice_id, "invoice")
            if invoice["status"] == "void":
                raise ConflictError("Invoice is already void.")
            if invoice["status"] == "written_off":
                raise ConflictError(
                    "A written-off invoice cannot be voided.")
            if self._invoice_paid(conn, invoice_id) != 0:
                raise ConflictError(
                    "Refund payments before voiding this invoice.")
            conn.execute(
                "UPDATE invoices SET status='void' WHERE id=?",
                (invoice_id,))
            return self._invoice_dict(
                conn, self._get(conn, "invoices", invoice_id, "invoice"))

    def write_off_invoice(self, invoice_id, now=None):
        with self.store.transaction() as conn:
            invoice = self._get(conn, "invoices", invoice_id, "invoice")
            if invoice["status"] not in ("open", "partial"):
                raise ConflictError(
                    f"Only an open/partial invoice can be written off "
                    f"(this one is {invoice['status']}).")
            conn.execute(
                "UPDATE invoices SET status='written_off' WHERE id=?",
                (invoice_id,))
            return self._invoice_dict(
                conn, self._get(conn, "invoices", invoice_id, "invoice"))

    def list_payments(self, invoice_id=None):
        with self.store.read() as conn:
            if invoice_id is not None:
                rows = conn.execute(
                    "SELECT * FROM payments WHERE invoice_id=? "
                    "ORDER BY id", (invoice_id,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM payments ORDER BY id").fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------ gift cards
    @staticmethod
    def _gift_card_dict(row):
        return dict(row)

    def issue_gift_card(self, amount_cents, code=None, expires_on="",
                        purchaser_client_id=None, recipient_name="",
                        now=None):
        """Issue a gift card. This is a liability, not revenue, so no
        invoice is created; take payment at the till separately."""
        now = self._now(now)
        d.require_positive_int(amount_cents, "amount_cents")
        expires = d.parse_date(expires_on, "expires_on", required=False)
        if expires and expires < now.date():
            raise ValidationError("expires_on is in the past.")
        with self.store.transaction() as conn:
            if purchaser_client_id is not None:
                self._get(conn, "clients", purchaser_client_id, "client")
            if code is None:
                for _ in range(20):
                    candidate = "SPA-" + secrets.token_hex(5).upper()
                    if not conn.execute(
                            "SELECT 1 FROM gift_cards WHERE code=?",
                            (candidate,)).fetchone():
                        code = candidate
                        break
                else:  # pragma: no cover - astronomically unlikely
                    raise ConflictError("Could not generate a card code.")
            else:
                code = d.require_text(code, "code", max_len=100)
                if conn.execute("SELECT 1 FROM gift_cards WHERE code=?",
                                (code,)).fetchone():
                    raise ConflictError(
                        f"Gift card code {code!r} already exists.")
            cur = conn.execute(
                "INSERT INTO gift_cards(code, initial_cents, "
                "balance_cents, status, expires_on, "
                "purchaser_client_id, recipient_name, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (code, amount_cents, amount_cents, "active",
                 d.fmt_date(expires), purchaser_client_id,
                 d.require_text(recipient_name, "recipient_name",
                                required=False),
                 d.fmt_dt(now)))
            card_id = cur.lastrowid
            conn.execute(
                "INSERT INTO gift_card_ledger(gift_card_id, "
                "delta_cents, kind, note, created_at) VALUES (?,?,?,?,?)",
                (card_id, amount_cents, "issue", "Gift card issued",
                 d.fmt_dt(now)))
            return self._gift_card_dict(
                self._get(conn, "gift_cards", card_id, "gift card"))

    def get_gift_card(self, code=None, gift_card_id=None):
        with self.store.read() as conn:
            card = self._gift_card_dict(
                self._gift_card_row(conn, code, gift_card_id))
            card["ledger"] = [dict(r) for r in conn.execute(
                "SELECT * FROM gift_card_ledger WHERE gift_card_id=? "
                "ORDER BY id", (card["id"],))]
            return card

    def list_gift_cards(self, status=None):
        with self.store.read() as conn:
            if status is not None:
                d.require_choice(status, d.GIFT_CARD_STATUSES, "status")
                rows = conn.execute(
                    "SELECT * FROM gift_cards WHERE status=? ORDER BY id",
                    (status,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM gift_cards ORDER BY id").fetchall()
            return [self._gift_card_dict(r) for r in rows]

    def cancel_gift_card(self, code=None, gift_card_id=None, now=None):
        now = self._now(now)
        with self.store.transaction() as conn:
            card = self._gift_card_row(conn, code, gift_card_id)
            if card["status"] in ("cancelled", "expired"):
                raise ConflictError(
                    f"Gift card is already {card['status']}.")
            if card["balance_cents"] > 0:
                conn.execute(
                    "INSERT INTO gift_card_ledger(gift_card_id, "
                    "delta_cents, kind, note, created_at) "
                    "VALUES (?,?,?,?,?)",
                    (card["id"], -card["balance_cents"], "cancel",
                     "Gift card cancelled", d.fmt_dt(now)))
            conn.execute(
                "UPDATE gift_cards SET balance_cents=0, "
                "status='cancelled' WHERE id=?", (card["id"],))
            return self._gift_card_dict(
                self._get(conn, "gift_cards", card["id"], "gift card"))

    # ---------------------------------------------------------------- retail
    def sell_retail(self, items, client_id=None, pay_method=None,
                    gift_card_code=None, now=None):
        """Sell retail products: stock decremented and invoice created
        atomically. items: [(product_id, qty), ...] or dicts.
        pay_method, if given, pays the invoice in full immediately."""
        now = self._now(now)
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError(
                "items must be a non-empty list of (product_id, qty) "
                "pairs or {product_id, qty} objects.")
        normalized = []
        seen = set()
        for item in items:
            if isinstance(item, dict):
                product_id = item.get("product_id")
                qty = item.get("qty", 1)
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                product_id, qty = item
            else:
                raise ValidationError(
                    "Each retail item must be a (product_id, qty) "
                    "pair or {product_id, qty} object.")
            d.require_positive_int(product_id, "product_id")
            d.require_positive_int(qty, "qty")
            if product_id in seen:
                raise ValidationError(
                    "Each product may appear once per sale; combine "
                    "quantities.")
            seen.add(product_id)
            normalized.append((product_id, qty))
        if pay_method is not None:
            d.require_choice(pay_method, d.PAYMENT_METHODS, "pay_method")
        with self.store.transaction() as conn:
            if client_id is not None:
                self._get(conn, "clients", client_id, "client")
            lines = []
            sold = []
            for product_id, qty in normalized:
                product = self._get(conn, "products", product_id,
                                    "product")
                if not product["active"]:
                    raise ConflictError(
                        f"Product {product['name']!r} is not active.")
                if product["stock"] < qty:
                    raise ConflictError(
                        f"Insufficient stock for {product['name']!r}: "
                        f"have {product['stock']}, need {qty}.")
                lines.append((product["name"], qty,
                              product["price_cents"]))
                sold.append((product, qty))
            for product, qty in sold:
                conn.execute(
                    "UPDATE products SET stock=stock-? WHERE id=?",
                    (qty, product["id"]))
            invoice = self._create_invoice(conn, client_id, "retail",
                                           None, lines, now)
            result = {"invoice": invoice, "items": [
                {"product_id": p["id"], "name": p["name"], "qty": q,
                 "unit_net_cents": p["price_cents"],
                 "stock_after": p["stock"] - q} for p, q in sold]}
            if pay_method is not None and invoice["total_cents"] > 0:
                # Inline payment so the whole sale stays one transaction.
                self._pay_invoice_inline(
                    conn, invoice["id"], invoice["total_cents"],
                    pay_method, gift_card_code, now)
                result["invoice"] = self._invoice_dict(
                    conn, self._get(conn, "invoices", invoice["id"],
                                    "invoice"))
            return result

    def _pay_invoice_inline(self, conn, invoice_id, amount_cents,
                            method, gift_card_code, now):
        card_id = None
        if method == "gift_card":
            if not gift_card_code:
                raise ValidationError(
                    "gift_card_code is required for gift-card payment.")
            card = self._gift_card_row(conn, gift_card_code)
            card_id = card["id"]
            if card["status"] != "active":
                raise ConflictError(
                    f"Gift card is {card['status']}, not active.")
            if card["expires_on"] and \
                    card["expires_on"] < d.fmt_date(now.date()):
                raise ConflictError("Gift card has expired.")
            if card["balance_cents"] < amount_cents:
                raise ConflictError(
                    "Gift card balance is "
                    f"{card['balance_cents']} cents, payment is "
                    f"{amount_cents} cents.")
            new_balance = card["balance_cents"] - amount_cents
            conn.execute(
                "UPDATE gift_cards SET balance_cents=?, status=? "
                "WHERE id=?",
                (new_balance,
                 "depleted" if new_balance == 0 else "active", card_id))
            conn.execute(
                "INSERT INTO gift_card_ledger(gift_card_id, "
                "delta_cents, kind, invoice_id, note, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (card_id, -amount_cents, "redeem", invoice_id,
                 "Redeemed against invoice", d.fmt_dt(now)))
        conn.execute(
            "INSERT INTO payments(invoice_id, amount_cents, method, "
            "kind, gift_card_id, note, created_at) VALUES (?,?,?,?,?,?,?)",
            (invoice_id, amount_cents, method, "payment", card_id, "",
             d.fmt_dt(now)))
        self._refresh_invoice_status(conn, invoice_id)

    # ------------------------------------------------------ packages/credits
    def _package_balance(self, conn, package_id):
        row = conn.execute(
            "SELECT COALESCE(SUM(delta), 0) FROM credit_ledger "
            "WHERE client_package_id=?", (package_id,)).fetchone()
        return row[0]

    def _package_dict(self, conn, row):
        out = dict(row)
        out["balance"] = self._package_balance(conn, row["id"])
        plan = conn.execute(
            "SELECT name FROM package_plans WHERE id=?",
            (row["plan_id"],)).fetchone()
        out["plan_name"] = plan[0] if plan else ""
        return out

    def _refresh_package_status(self, conn, package_id, today):
        row = self._get(conn, "client_packages", package_id, "package")
        if row["status"] in ("frozen", "cancelled", "expired"):
            return row["status"]
        balance = self._package_balance(conn, package_id)
        if row["expires_on"] < d.fmt_date(today):
            status = "expired"
            if balance > 0:
                # Ledger the expiry so an expired package never
                # silently holds a balance.
                conn.execute(
                    "INSERT INTO credit_ledger(client_package_id, "
                    "client_id, delta, kind, note, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (package_id, row["client_id"], -balance,
                     "expire", "Package expired",
                     d.fmt_date(today) + "T00:00:00"))
        elif balance <= 0:
            status = "exhausted"
        else:
            status = "active"
        conn.execute(
            "UPDATE client_packages SET status=? WHERE id=?",
            (status, package_id))
        return status

    def purchase_package(self, client_id, plan_id, starts_on=None,
                         pay_method=None, gift_card_code=None, now=None):
        now = self._now(now)
        start = d.parse_date(starts_on, "starts_on", required=False) \
            or now.date()
        if pay_method is not None:
            d.require_choice(pay_method, d.PAYMENT_METHODS, "pay_method")
        with self.store.transaction() as conn:
            client = self._get(conn, "clients", client_id, "client")
            if client["status"] == "left":
                raise ConflictError(
                    "A client who has left cannot buy a package.")
            plan = self._get(conn, "package_plans", plan_id,
                             "package plan")
            if not plan["active"]:
                raise ConflictError(
                    f"Package plan {plan['name']!r} is not active.")
            expires = start + timedelta(days=plan["valid_days"] - 1)
            if expires < now.date():
                raise ConflictError(
                    f"That package would already be expired "
                    f"(starts {d.fmt_date(start)}, expires "
                    f"{d.fmt_date(expires)}); refusing to take "
                    "payment for unusable credits.")
            if plan["intro_only"] and conn.execute(
                    "SELECT 1 FROM client_packages cp JOIN "
                    "package_plans pp ON pp.id=cp.plan_id WHERE "
                    "cp.client_id=? AND pp.intro_only=1",
                    (client_id,)).fetchone():
                raise ConflictError(
                    "Introductory packages are one per client; "
                    "this client has already bought one.")
            invoice = self._create_invoice(
                conn, client_id, "package", None,
                [(plan["name"], 1, plan["price_cents"])], now)
            cur = conn.execute(
                "INSERT INTO client_packages(client_id, plan_id, "
                "credits_total, price_cents, starts_on, expires_on, "
                "status, freeze_allowance_days, invoice_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (client_id, plan_id, plan["credits"],
                 plan["price_cents"], d.fmt_date(start),
                 d.fmt_date(expires), "active",
                 plan["freeze_allowance_days"], invoice["id"],
                 d.fmt_dt(now)))
            package_id = cur.lastrowid
            conn.execute(
                "UPDATE invoices SET ref_id=? WHERE id=?",
                (package_id, invoice["id"]))
            conn.execute(
                "INSERT INTO credit_ledger(client_package_id, "
                "client_id, delta, kind, note, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (package_id, client_id, plan["credits"], "grant",
                 "Package purchased", d.fmt_dt(now)))
            if pay_method is not None and invoice["total_cents"] > 0:
                self._pay_invoice_inline(
                    conn, invoice["id"], invoice["total_cents"],
                    pay_method, gift_card_code, now)
            self._refresh_package_status(conn, package_id, now.date())
            package = self._package_dict(
                conn, self._get(conn, "client_packages", package_id,
                                "package"))
            package["invoice"] = self._invoice_dict(
                conn, self._get(conn, "invoices", invoice["id"],
                                "invoice"))
            return package

    def get_package(self, package_id):
        with self.store.read() as conn:
            package = self._package_dict(
                conn, self._get(conn, "client_packages", package_id,
                                "package"))
            package["ledger"] = [dict(r) for r in conn.execute(
                "SELECT * FROM credit_ledger WHERE client_package_id=? "
                "ORDER BY id", (package_id,))]
            return package

    def list_packages(self, client_id=None, status=None):
        with self.store.read() as conn:
            sql = "SELECT * FROM client_packages WHERE 1=1"
            params = []
            if client_id is not None:
                sql += " AND client_id=?"
                params.append(client_id)
            if status is not None:
                d.require_choice(status, d.PACKAGE_STATUSES, "status")
                sql += " AND status=?"
                params.append(status)
            rows = conn.execute(sql + " ORDER BY expires_on, id",
                                params).fetchall()
            return [self._package_dict(conn, r) for r in rows]

    def client_credit_balance(self, client_id, on_date=None, now=None):
        """Usable credits: active packages valid on the given date."""
        now = self._now(now)
        on = d.parse_date(on_date, "on_date", required=False) \
            or now.date()
        with self.store.read() as conn:
            self._get(conn, "clients", client_id, "client")
            rows = conn.execute(
                "SELECT * FROM client_packages WHERE client_id=? AND "
                "status='active' AND starts_on<=? AND expires_on>=? "
                "ORDER BY expires_on, id",
                (client_id, d.fmt_date(on), d.fmt_date(on))).fetchall()
            packages = []
            total = 0
            for row in rows:
                balance = self._package_balance(conn, row["id"])
                if balance > 0:
                    packages.append({"package_id": row["id"],
                                     "balance": balance,
                                     "expires_on": row["expires_on"]})
                    total += balance
            return {"client_id": client_id, "on_date": d.fmt_date(on),
                    "usable_credits": total, "packages": packages}

    def _consume_credits(self, conn, client_id, amount, appointment_id,
                         on_date, now):
        rows = conn.execute(
            "SELECT * FROM client_packages WHERE client_id=? AND "
            "status='active' AND starts_on<=? AND expires_on>=? "
            "ORDER BY expires_on, id",
            (client_id, d.fmt_date(on_date),
             d.fmt_date(on_date))).fetchall()
        available = [(r, self._package_balance(conn, r["id"]))
                     for r in rows]
        total = sum(b for _, b in available if b > 0)
        if total < amount:
            raise ConflictError(
                f"Insufficient package credits: need {amount}, "
                f"usable {total} on {d.fmt_date(on_date)}.")
        remaining = amount
        allocations = []
        for row, balance in available:
            if remaining <= 0:
                break
            if balance <= 0:
                continue
            take = min(balance, remaining)
            conn.execute(
                "INSERT INTO credit_ledger(client_package_id, "
                "client_id, delta, kind, appointment_id, note, "
                "created_at) VALUES (?,?,?,?,?,?,?)",
                (row["id"], client_id, -take, "consume",
                 appointment_id, "Reserved for appointment",
                 d.fmt_dt(now)))
            allocations.append({"package_id": row["id"],
                                "credits": take})
            remaining -= take
            self._refresh_package_status(conn, row["id"], now.date())
        return allocations

    def adjust_credits(self, package_id, delta, note="", now=None):
        now = self._now(now)
        d.require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta must not be zero.")
        with self.store.transaction() as conn:
            package = self._get(conn, "client_packages", package_id,
                                "package")
            if package["status"] in ("cancelled", "expired") or \
                    package["expires_on"] < d.fmt_date(now.date()):
                raise ConflictError(
                    "Cannot adjust a cancelled/expired package.")
            balance = self._package_balance(conn, package_id)
            if balance + delta < 0:
                raise ConflictError(
                    f"Credit balance cannot go negative (have "
                    f"{balance}, delta {delta}).")
            conn.execute(
                "INSERT INTO credit_ledger(client_package_id, "
                "client_id, delta, kind, note, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (package_id, package["client_id"], delta, "adjust",
                 d.require_text(note, "note", required=False),
                 d.fmt_dt(now)))
            if package["status"] != "frozen":
                self._refresh_package_status(conn, package_id,
                                             now.date())
            return self._package_dict(
                conn, self._get(conn, "client_packages", package_id,
                                "package"))

    def freeze_package(self, package_id, now=None):
        now = self._now(now)
        with self.store.transaction() as conn:
            package = self._get(conn, "client_packages", package_id,
                                "package")
            if package["status"] != "active":
                raise ConflictError(
                    f"Only an active package can be frozen (this one "
                    f"is {package['status']}).")
            remaining = package["freeze_allowance_days"] - \
                package["frozen_days_used"]
            if remaining <= 0:
                raise ConflictError(
                    "No freeze allowance remains on this package.")
            conn.execute(
                "UPDATE client_packages SET status='frozen', "
                "frozen_since=? WHERE id=?",
                (d.fmt_dt(now), package_id))
            return self._package_dict(
                conn, self._get(conn, "client_packages", package_id,
                                "package"))

    def unfreeze_package(self, package_id, now=None):
        """Unfreeze; expiry extends by frozen days, capped at the
        remaining freeze allowance (excess frozen days are lost)."""
        now = self._now(now)
        with self.store.transaction() as conn:
            package = self._get(conn, "client_packages", package_id,
                                "package")
            if package["status"] != "frozen":
                raise ConflictError(
                    f"Package is {package['status']}, not frozen.")
            raw_since = package["frozen_since"]
            if "T" in raw_since or " " in raw_since:
                frozen_since = d.parse_datetime(raw_since,
                                                "frozen_since")
            else:  # legacy date-only value: frozen from midnight
                frozen_since = d.parse_datetime(
                    raw_since + "T00:00:00", "frozen_since")
            # Whole elapsed 24-hour periods, not calendar dates:
            # freezing at 23:00 and unfreezing at 01:00 next day
            # has not consumed a freeze day.
            frozen_days = max(
                0, int((now - frozen_since).total_seconds()
                       // 86400))
            remaining = package["freeze_allowance_days"] - \
                package["frozen_days_used"]
            extension = min(frozen_days, remaining)
            new_expiry = d.parse_date(package["expires_on"],
                                      "expires_on") + timedelta(
                                          days=extension)
            conn.execute(
                "UPDATE client_packages SET status='active', "
                "frozen_since='', frozen_days_used=?, expires_on=? "
                "WHERE id=?",
                (package["frozen_days_used"] + extension,
                 d.fmt_date(new_expiry), package_id))
            self._refresh_package_status(conn, package_id, now.date())
            return self._package_dict(
                conn, self._get(conn, "client_packages", package_id,
                                "package"))

    def cancel_package(self, package_id, now=None):
        """Cancel a package, forfeiting remaining credits. Money
        refunds are handled separately via refund_invoice."""
        now = self._now(now)
        with self.store.transaction() as conn:
            package = self._get(conn, "client_packages", package_id,
                                "package")
            if package["status"] in ("cancelled", "expired"):
                raise ConflictError(
                    f"Package is already {package['status']}.")
            reserved = conn.execute(
                "SELECT COUNT(DISTINCT cl.appointment_id) FROM "
                "credit_ledger cl JOIN appointments a "
                "ON a.id=cl.appointment_id WHERE "
                "cl.client_package_id=? AND cl.kind='consume' AND "
                "a.status IN ('booked','checked_in') AND NOT EXISTS "
                "(SELECT 1 FROM credit_ledger x WHERE "
                "x.appointment_id=cl.appointment_id AND x.kind IN "
                "('refund','forfeit'))", (package_id,)).fetchone()[0]
            if reserved:
                raise ConflictError(
                    f"This package has credits reserved by "
                    f"{reserved} upcoming appointment(s); cancel "
                    "those appointments first so refunded credits "
                    "are not trapped in a cancelled package.")
            balance = self._package_balance(conn, package_id)
            if balance > 0:
                conn.execute(
                    "INSERT INTO credit_ledger(client_package_id, "
                    "client_id, delta, kind, note, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (package_id, package["client_id"], -balance,
                     "forfeit", "Package cancelled", d.fmt_dt(now)))
            conn.execute(
                "UPDATE client_packages SET status='cancelled', "
                "frozen_since='' WHERE id=?", (package_id,))
            return self._package_dict(
                conn, self._get(conn, "client_packages", package_id,
                                "package"))

    # ---------------------------------------------------------- appointments
    def _appointment_dict(self, conn, row):
        out = dict(row)
        out["addons"] = [dict(r) for r in conn.execute(
            "SELECT aa.addon_id, a.name, aa.price_cents, "
            "aa.duration_minutes FROM appointment_addons aa "
            "JOIN addons a ON a.id=aa.addon_id "
            "WHERE aa.appointment_id=? ORDER BY aa.addon_id",
            (row["id"],))]
        return out

    def get_appointment(self, appointment_id):
        with self.store.read() as conn:
            return self._appointment_dict(
                conn, self._get(conn, "appointments", appointment_id,
                                "appointment"))

    def list_appointments(self, client_id=None, therapist_id=None,
                          room_id=None, status=None, from_dt=None,
                          to_dt=None):
        with self.store.read() as conn:
            sql = "SELECT * FROM appointments WHERE 1=1"
            params = []
            for column, value in (("client_id", client_id),
                                  ("room_id", room_id)):
                if value is not None:
                    sql += f" AND {column}=?"
                    params.append(value)
            if therapist_id is not None:
                sql += " AND (therapist_id=? OR therapist2_id=?)"
                params += [therapist_id, therapist_id]
            if status is not None:
                d.require_choice(status, d.APPOINTMENT_STATUSES,
                                 "status")
                sql += " AND status=?"
                params.append(status)
            if from_dt is not None:
                sql += " AND starts_at>=?"
                params.append(d.fmt_dt(d.parse_datetime(from_dt,
                                                        "from_dt")))
            if to_dt is not None:
                sql += " AND starts_at<?"
                params.append(d.fmt_dt(d.parse_datetime(to_dt, "to_dt")))
            rows = conn.execute(sql + " ORDER BY starts_at, id",
                                params).fetchall()
            return [self._appointment_dict(conn, r) for r in rows]

    def _check_client_bookable(self, conn, client, service, on_date):
        if client["status"] != "active":
            raise ConflictError(
                f"Client {client['name']!r} is {client['status']}, "
                "not active.")
        if self._setting_int(conn, "consent_required"):
            if not client["consent_signed_on"]:
                raise ConflictError(
                    f"Client {client['name']!r} has no signed intake/"
                    "consent form.")
            if client["consent_expires_on"] and \
                    client["consent_expires_on"] < d.fmt_date(on_date):
                raise ConflictError(
                    f"Client {client['name']!r}'s consent form expired "
                    f"on {client['consent_expires_on']}.")
        flags = client["health_flags"]
        if isinstance(flags, str):
            flags = _loads(flags, [])
        blocked = d.contraindications(flags, bool(client["pregnant"]),
                                      service)
        if blocked:
            raise ConflictError(
                f"Treatment {service['name']!r} is contraindicated "
                f"for client health flag(s): {', '.join(blocked)}.")
        if service["is_prenatal"] and not client["pregnant"]:
            raise ConflictError(
                "Prenatal treatment is only for pregnant clients.")

    # Generic words that may follow the certification type in a
    # certificate's display name ("Prenatal Massage Certification"
    # is a prenatal certification; "NOT prenatal - revoked" is not).
    _CERT_SUFFIX_WORDS = {
        "massage", "therapy", "therapist", "certification",
        "certificate", "certified", "practitioner", "specialist",
        "license", "licence", "licensed", "training", "diploma",
        "course", "qualification", "credential"}
    _CERT_NEGATIONS = {
        "not", "no", "never", "revoked", "expired", "invalid",
        "suspended", "withdrawn", "former", "cancelled",
        "canceled", "void", "denied", "failed"}

    @classmethod
    def _cert_matches(cls, cert, required):
        """Exact certification-type match. An explicit cert_type
        must equal the requirement (case-insensitive). Without one,
        the certificate name must be exactly the requirement plus
        generic suffix words, with no negation/revocation words —
        substring matching let "NOT prenatal - revoked" qualify."""
        import re as _re

        def tokens(text):
            return _re.findall(r"[a-z0-9]+", (text or "").lower())

        required_tokens = tokens(required)
        if not required_tokens:
            return False
        cert_type = (cert.get("cert_type") or "").strip()
        if cert_type:
            return tokens(cert_type) == required_tokens
        name_tokens = tokens(cert.get("name"))
        if cls._CERT_NEGATIONS & set(name_tokens):
            return False
        if name_tokens[:len(required_tokens)] != required_tokens:
            return False
        return all(t in cls._CERT_SUFFIX_WORDS
                   for t in name_tokens[len(required_tokens):])

    def _check_therapist_bookable(self, conn, therapist, service,
                                  start, end, check_availability=True):
        if therapist["status"] != "active":
            raise ConflictError(
                f"Therapist {therapist['name']!r} is "
                f"{therapist['status']}, not active.")
        specialties = [r[0] for r in conn.execute(
            "SELECT specialty FROM therapist_specialties "
            "WHERE therapist_id=?", (therapist["id"],))]
        if service["required_specialty"] and \
                service["required_specialty"] not in specialties:
            raise ConflictError(
                f"Therapist {therapist['name']!r} lacks required "
                f"specialty {service['required_specialty']!r}.")
        required_certs = []
        if service["required_certification"]:
            required_certs.append(service["required_certification"])
        if service["is_prenatal"] and "prenatal" not in \
                [c.lower() for c in required_certs]:
            required_certs.append("prenatal")
        certs = [dict(r) for r in conn.execute(
            "SELECT * FROM therapist_certs WHERE therapist_id=?",
            (therapist["id"],))]
        for required in required_certs:
            matches = [c for c in certs
                       if self._cert_matches(c, required)]
            if not matches:
                raise ConflictError(
                    f"Therapist {therapist['name']!r} lacks required "
                    f"certification {required!r}.")
            on = d.fmt_date(start.date())
            valid = [c for c in matches
                     if (not c["issued_on"] or c["issued_on"] <= on)
                     and (not c["expires_on"]
                          or c["expires_on"] >= on)]
            if not valid:
                raise ConflictError(
                    f"Therapist {therapist['name']!r}'s "
                    f"{required!r} certification is not valid on "
                    f"{on} (not yet issued or expired).")
        if not check_availability:
            return
        availability = _loads(therapist["availability"], {})
        if not d.availability_covers(availability, start, end):
            raise ConflictError(
                f"Therapist {therapist['name']!r} is not available "
                "at that time.")

    def _check_conflicts(self, conn, start, buffer_end, therapist_ids,
                         room_id, client_ids, exclude_id=None):
        sql = ("SELECT * FROM appointments WHERE status IN "
               "('booked','checked_in','completed') "
               "AND starts_at<? AND buffer_end_at>?")
        params = [d.fmt_dt(buffer_end), d.fmt_dt(start)]
        if exclude_id is not None:
            sql += " AND id!=?"
            params.append(exclude_id)
        for row in conn.execute(sql, params).fetchall():
            if row["room_id"] == room_id:
                raise ConflictError(
                    "Room is already booked at that time "
                    f"(appointment {row['id']}).")
            booked_therapists = {row["therapist_id"],
                                 row["therapist2_id"]} - {None}
            if booked_therapists & set(therapist_ids):
                raise ConflictError(
                    "Therapist is already booked at that time "
                    f"(appointment {row['id']}).")
            booked_clients = {row["client_id"],
                              row["partner_client_id"]} - {None}
            if booked_clients & set(client_ids):
                raise ConflictError(
                    "Client already has an appointment at that time "
                    f"(appointment {row['id']}).")

    def _book(self, conn, client_id, service_id, room_id, therapist_id,
              starts_at, therapist2_id=None, partner_client_id=None,
              addon_ids=None, use_credit=False, notes="", now=None):
        now = now or self._now()
        start = d.parse_datetime(starts_at, "starts_at")
        if start < now:
            raise ConflictError("Cannot book an appointment in the past.")
        horizon = self._setting_int(conn, "booking_horizon_days")
        if start > now + timedelta(days=horizon):
            raise ConflictError(
                f"Appointments can be booked at most {horizon} days "
                "ahead.")
        client = self._client_dict(
            self._get(conn, "clients", client_id, "client"))
        service = self._service_dict(
            self._get(conn, "services", service_id, "service"))
        room = self._get(conn, "rooms", room_id, "room")
        therapist = self._get(conn, "therapists", therapist_id,
                              "therapist")
        if not service["active"]:
            raise ConflictError(
                f"Service {service['name']!r} is not active.")
        if not room["active"]:
            raise ConflictError(f"Room {room['name']!r} is not active.")
        # Room-type safety rules.
        if service["room_type"] and room["room_type"] != \
                service["room_type"]:
            raise ConflictError(
                f"Treatment {service['name']!r} requires a "
                f"{service['room_type']} room, not "
                f"{room['room_type']}.")
        if service["is_couples"]:
            if room["room_type"] != "couples" or room["capacity"] < 2:
                raise ConflictError(
                    "Couples treatment requires a couples room with "
                    "capacity at least 2.")
            if therapist2_id is None:
                raise ConflictError(
                    "Couples treatment requires two therapists.")
        elif therapist2_id is not None:
            raise ConflictError(
                "A second therapist is only for couples treatments.")
        if therapist2_id is not None and therapist2_id == therapist_id:
            raise ValidationError(
                "The two couples therapists must be different people.")
        if partner_client_id is not None:
            if not service["is_couples"]:
                raise ConflictError(
                    "A partner client is only for couples treatments.")
            if partner_client_id == client_id:
                raise ValidationError(
                    "Partner client must differ from the client.")
        # Partner is loaded before add-ons so allergen safety
        # covers both people in the room (couples).
        partner = None
        if partner_client_id is not None:
            partner = self._client_dict(self._get(
                conn, "clients", partner_client_id, "client"))
        # Add-ons: existence, active, allergy safety, extra duration.
        addon_rows = []
        seen_addons = set()
        for addon_id in (addon_ids or []):
            d.require_positive_int(addon_id, "addon_id")
            if addon_id in seen_addons:
                raise ValidationError("Duplicate add-on in booking.")
            seen_addons.add(addon_id)
            addon = self._addon_dict(
                self._get(conn, "addons", addon_id, "addon"))
            if not addon["active"]:
                raise ConflictError(
                    f"Add-on {addon['name']!r} is not active.")
            for person, label in ((client, "the client"),
                                  (partner, "the partner client")):
                if person is None:
                    continue
                clash = sorted(set(addon["allergen_tags"])
                               & set(person["allergies"]))
                if clash:
                    raise ConflictError(
                        f"Add-on {addon['name']!r} contains "
                        f"allergen(s) {label} is allergic to: "
                        f"{', '.join(clash)}.")
            addon_rows.append(addon)
        duration = service["duration_minutes"] + sum(
            a["duration_minutes"] for a in addon_rows)
        end = start + timedelta(minutes=duration)
        buffer_end = end + timedelta(minutes=service["buffer_minutes"])
        if end.date() != start.date() and not (
                end.time().isoformat() == "00:00:00"
                and end.date() == start.date() + timedelta(days=1)):
            raise ConflictError(
                "Treatment would run past midnight; book earlier.")
        # People safety/eligibility.
        self._check_client_bookable(conn, client, service, start.date())
        if partner is not None:
            self._check_client_bookable(conn, partner, service,
                                        start.date())
        self._check_therapist_bookable(conn, therapist, service,
                                       start, end)
        therapist_ids = [therapist_id]
        if therapist2_id is not None:
            therapist2 = self._get(conn, "therapists", therapist2_id,
                                   "therapist")
            self._check_therapist_bookable(conn, therapist2, service,
                                           start, end)
            therapist_ids.append(therapist2_id)
        client_ids = [client_id] + ([partner_client_id]
                                    if partner_client_id else [])
        self._check_conflicts(conn, start, buffer_end, therapist_ids,
                              room_id, client_ids)
        addons_cents = sum(a["price_cents"] for a in addon_rows)
        credits_used = service["credit_cost"] if use_credit else 0
        cur = conn.execute(
            "INSERT INTO appointments(client_id, partner_client_id, "
            "service_id, room_id, therapist_id, therapist2_id, "
            "starts_at, ends_at, buffer_end_at, status, "
            "service_price_cents, addons_cents, credits_used, notes, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (client_id, partner_client_id, service_id, room_id,
             therapist_id, therapist2_id, d.fmt_dt(start), d.fmt_dt(end),
             d.fmt_dt(buffer_end), "booked", service["price_cents"],
             addons_cents, credits_used,
             d.require_text(notes, "notes", required=False,
                            max_len=2000),
             d.fmt_dt(now)))
        appointment_id = cur.lastrowid
        for addon in addon_rows:
            conn.execute(
                "INSERT INTO appointment_addons(appointment_id, "
                "addon_id, price_cents, duration_minutes) "
                "VALUES (?,?,?,?)",
                (appointment_id, addon["id"], addon["price_cents"],
                 addon["duration_minutes"]))
        allocations = []
        if use_credit:
            # Raises (rolling back the whole booking) if credits are
            # insufficient, frozen, or expired on the treatment date.
            allocations = self._consume_credits(
                conn, client_id, credits_used, appointment_id,
                start.date(), now)
        lines = []
        if use_credit:
            lines.append((f"{service['name']} (package credit)", 1, 0))
        else:
            lines.append((service["name"], 1, service["price_cents"]))
        for addon in addon_rows:
            lines.append((f"Add-on: {addon['name']}", 1,
                          addon["price_cents"]))
        invoice = self._create_invoice(conn, client_id, "appointment",
                                       appointment_id, lines, now)
        conn.execute(
            "UPDATE appointments SET invoice_id=? WHERE id=?",
            (invoice["id"], appointment_id))
        result = self._appointment_dict(
            conn, self._get(conn, "appointments", appointment_id,
                            "appointment"))
        result["invoice"] = invoice
        result["credit_allocations"] = allocations
        return result

    def book_appointment(self, client_id, service_id, room_id,
                         therapist_id, starts_at, therapist2_id=None,
                         partner_client_id=None, addon_ids=None,
                         use_credit=False, notes="", now=None):
        now = self._now(now)
        use_credit = d.require_bool(use_credit, "use_credit")
        with self.store.transaction() as conn:
            return self._book(conn, client_id, service_id, room_id,
                              therapist_id, starts_at, therapist2_id,
                              partner_client_id, addon_ids, use_credit,
                              notes, now)

    def check_in(self, appointment_id, now=None):
        now = self._now(now)
        with self.store.transaction() as conn:
            appt = self._get(conn, "appointments", appointment_id,
                             "appointment")
            if appt["status"] != "booked":
                raise ConflictError(
                    f"Only a booked appointment can check in (this "
                    f"one is {appt['status']}).")
            start = d.parse_datetime(appt["starts_at"])
            end = d.parse_datetime(appt["ends_at"])
            early = self._setting_int(conn, "checkin_early_minutes")
            if now < start - timedelta(minutes=early):
                raise ConflictError(
                    f"Check-in opens {early} minutes before the "
                    "appointment.")
            if now >= end:
                raise ConflictError(
                    "The treatment time has already ended; "
                    "check-in is closed (the cleanup buffer is "
                    "not treatment time).")
            # Safety re-check: health, consent, allergies,
            # therapist status/certification and room/service
            # availability may all have changed since booking.
            service = self._service_dict(self._get(
                conn, "services", appt["service_id"], "service"))
            if not service["active"]:
                raise ConflictError(
                    f"Service {service['name']!r} is no longer "
                    "active.")
            room = self._get(conn, "rooms", appt["room_id"], "room")
            if not room["active"]:
                raise ConflictError(
                    f"Room {room['name']!r} is no longer active.")
            people = [self._client_dict(self._get(
                conn, "clients", appt["client_id"], "client"))]
            if appt["partner_client_id"]:
                people.append(self._client_dict(self._get(
                    conn, "clients", appt["partner_client_id"],
                    "client")))
            for person in people:
                self._check_client_bookable(conn, person, service,
                                            start.date())
            addons = [self._addon_dict(self._get(
                conn, "addons", r["addon_id"], "addon"))
                for r in conn.execute(
                    "SELECT addon_id FROM appointment_addons "
                    "WHERE appointment_id=?", (appointment_id,))]
            for addon in addons:
                for person in people:
                    clash = sorted(set(addon["allergen_tags"])
                                   & set(person["allergies"]))
                    if clash:
                        raise ConflictError(
                            f"Add-on {addon['name']!r} contains "
                            f"allergen(s) client {person['name']!r} "
                            f"is allergic to: {', '.join(clash)}.")
            for therapist_id in (appt["therapist_id"],
                                 appt["therapist2_id"]):
                if therapist_id:
                    therapist = self._get(conn, "therapists",
                                          therapist_id, "therapist")
                    self._check_therapist_bookable(
                        conn, therapist, service, start, end,
                        check_availability=False)
            conn.execute(
                "UPDATE appointments SET status='checked_in' "
                "WHERE id=?", (appointment_id,))
            return self._appointment_dict(
                conn, self._get(conn, "appointments", appointment_id,
                                "appointment"))

    def complete_appointment(self, appointment_id, now=None):
        now = self._now(now)
        with self.store.transaction() as conn:
            appt = self._get(conn, "appointments", appointment_id,
                             "appointment")
            if appt["status"] != "checked_in":
                raise ConflictError(
                    "Only a checked-in appointment can be completed "
                    f"(this one is {appt['status']}).")
            if now < d.parse_datetime(appt["starts_at"]):
                raise ConflictError(
                    "Cannot complete an appointment before it "
                    "starts.")
            # Snapshot payroll rates at completion so a later rate
            # change never rewrites historical payroll.
            therapist = self._get(conn, "therapists",
                                  appt["therapist_id"], "therapist")
            fee2 = share2 = None
            if appt["therapist2_id"]:
                therapist2 = self._get(conn, "therapists",
                                       appt["therapist2_id"],
                                       "therapist")
                fee2 = therapist2["per_treatment_fee_cents"]
                share2 = therapist2["revenue_share_bps"]
            conn.execute(
                "UPDATE appointments SET status='completed', "
                "therapist_fee_cents=?, therapist_share_bps=?, "
                "therapist2_fee_cents=?, therapist2_share_bps=? "
                "WHERE id=?",
                (therapist["per_treatment_fee_cents"],
                 therapist["revenue_share_bps"], fee2, share2,
                 appointment_id))
            return self._appointment_dict(
                conn, self._get(conn, "appointments", appointment_id,
                                "appointment"))

    def _settle_cancelled_invoice(self, conn, appt, fee_net_cents,
                                  now):
        """Settle the appointment invoice on cancellation/no-show.

        Money paid is refunded minus any fee. Allocation is
        per-source and consistent: the fee is retained from cash
        first, then from gift cards in card-id order, and each
        card is refunded exactly what it paid minus exactly the
        slice retained from it; the fee invoice records one
        payment row per retained source. (Attributing the whole
        retained gift amount to the first card while refunding
        that card in full created money on a later fee refund.)

        Gift money returns to its card (an expired card is revived
        with extended expiry); money from a since-cancelled card
        is refunded in cash instead, so cancellation never gets
        stuck. The fee is taxed at the original invoice's rate,
        and a void/written-off original keeps its status."""
        invoice_id = appt["invoice_id"]
        result = {"refund_cents": 0, "fee_invoice_id": None,
                  "fee_net_cents": fee_net_cents}
        paid_cash = 0
        paid_gift = {}  # card_id -> net paid by that card
        invoice = None
        if invoice_id:
            invoice = self._get(conn, "invoices", invoice_id,
                                "invoice")
            for row in conn.execute(
                    "SELECT * FROM payments WHERE invoice_id=?",
                    (invoice_id,)):
                signed = row["amount_cents"] if row["kind"] == \
                    "payment" else -row["amount_cents"]
                if row["gift_card_id"] and (
                        row["method"] == "gift_card"
                        or row["kind"] == "refund"):
                    paid_gift[row["gift_card_id"]] = \
                        paid_gift.get(row["gift_card_id"], 0) + signed
                else:
                    paid_cash += signed
        paid_gift = {k: v for k, v in paid_gift.items() if v != 0}
        total_paid = paid_cash + sum(paid_gift.values())
        rate = invoice["tax_rate_bps"] if invoice is not None \
            else self._setting_int(conn, "tax_rate_bps")
        gross_fee = fee_net_cents + d.tax_cents(fee_net_cents, rate) \
            if fee_net_cents else 0
        retained = min(max(total_paid, 0), gross_fee)
        retained_cash = min(max(paid_cash, 0), retained)
        retained_gift_total = retained - retained_cash
        # Retain from gift cards in card-id order; refund the rest
        # to the same card it came from.
        retained_by_card = {}
        remaining_retained = retained_gift_total
        for card_id in sorted(paid_gift):
            take = min(max(paid_gift[card_id], 0),
                       remaining_retained)
            if take > 0:
                retained_by_card[card_id] = take
                remaining_retained -= take
        refund_cash = paid_cash - retained_cash
        refund_total = 0
        if invoice_id:
            for card_id in sorted(paid_gift):
                refund = paid_gift[card_id] - \
                    retained_by_card.get(card_id, 0)
                if refund <= 0:
                    continue
                card = self._get(conn, "gift_cards", card_id,
                                 "gift card")
                if card["status"] == "cancelled":
                    conn.execute(
                        "INSERT INTO payments(invoice_id, "
                        "amount_cents, method, kind, gift_card_id, "
                        "note, created_at) VALUES (?,?,?,?,?,?,?)",
                        (invoice_id, refund, "cash", "refund",
                         card_id,
                         "Cancellation settlement (gift card "
                         "cancelled; refunded in cash)",
                         d.fmt_dt(now)))
                else:
                    conn.execute(
                        "INSERT INTO payments(invoice_id, "
                        "amount_cents, method, kind, gift_card_id, "
                        "note, created_at) VALUES (?,?,?,?,?,?,?)",
                        (invoice_id, refund, "gift_card", "refund",
                         card_id, "Cancellation settlement",
                         d.fmt_dt(now)))
                    self._restore_gift_card(conn, card_id, refund,
                                            invoice_id, now)
                refund_total += refund
            if refund_cash > 0:
                conn.execute(
                    "INSERT INTO payments(invoice_id, amount_cents, "
                    "method, kind, note, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (invoice_id, refund_cash, "cash", "refund",
                     "Cancellation settlement", d.fmt_dt(now)))
                refund_total += refund_cash
            if invoice["status"] not in ("void", "written_off"):
                conn.execute(
                    "UPDATE invoices SET status='void' WHERE id=?",
                    (invoice_id,))
        result["refund_cents"] = refund_total
        if fee_net_cents > 0:
            fee_invoice = self._create_invoice(
                conn, appt["client_id"], "fee", appt["id"],
                [("Cancellation / no-show fee", 1, fee_net_cents)],
                now, tax_rate_bps=rate)
            result["fee_invoice_id"] = fee_invoice["id"]
            if retained_cash > 0:
                conn.execute(
                    "INSERT INTO payments(invoice_id, amount_cents, "
                    "method, kind, note, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (fee_invoice["id"], retained_cash, "cash",
                     "payment", "Retained from cancelled appointment",
                     d.fmt_dt(now)))
            for card_id in sorted(retained_by_card):
                amount = retained_by_card[card_id]
                card = self._get(conn, "gift_cards", card_id,
                                 "gift card")
                # The gift money was already redeemed; record
                # which card funded this exact retained slice
                # without re-debiting it. A cancelled card's slice
                # is recorded as cash so a later fee refund can
                # actually be paid out.
                method = "cash" if card["status"] == "cancelled" \
                    else "gift_card"
                conn.execute(
                    "INSERT INTO payments(invoice_id, amount_cents, "
                    "method, kind, gift_card_id, note, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (fee_invoice["id"], amount, method, "payment",
                     card_id,
                     "Retained from cancelled appointment",
                     d.fmt_dt(now)))
            self._refresh_invoice_status(conn, fee_invoice["id"])
        return result

    def _release_credits(self, conn, appt, outcome, now):
        """Refund or forfeit credits reserved for an appointment.
        Returns credits refunded. A refund into a cancelled or
        expired package reactivates it with a 90-day expiry
        extension, so paid credits are never trapped; only the
        refunded credits come back, forfeited ones stay gone."""
        consumes = conn.execute(
            "SELECT * FROM credit_ledger WHERE appointment_id=? AND "
            "kind='consume'", (appt["id"],)).fetchall()
        if not consumes:
            return 0
        already = conn.execute(
            "SELECT COUNT(*) FROM credit_ledger WHERE "
            "appointment_id=? AND kind IN ('refund','forfeit')",
            (appt["id"],)).fetchone()[0]
        if already:
            return 0
        refunded = 0
        for entry in consumes:
            amount = -entry["delta"]
            if outcome in ("free", "spa", "excused"):
                conn.execute(
                    "INSERT INTO credit_ledger(client_package_id, "
                    "client_id, delta, kind, appointment_id, note, "
                    "created_at) VALUES (?,?,?,?,?,?,?)",
                    (entry["client_package_id"], entry["client_id"],
                     amount, "refund", appt["id"],
                     "Cancellation credit refund", d.fmt_dt(now)))
                refunded += amount
                package = self._get(conn, "client_packages",
                                    entry["client_package_id"],
                                    "package")
                if package["status"] in ("cancelled", "expired") or (
                        package["status"] != "frozen"
                        and package["expires_on"]
                        < d.fmt_date(now.date())):
                    new_expiry = max(
                        package["expires_on"],
                        d.fmt_date(now.date() + timedelta(days=90)))
                    conn.execute(
                        "UPDATE client_packages SET "
                        "status='active', expires_on=?, "
                        "frozen_since='' WHERE id=?",
                        (new_expiry, package["id"]))
                elif package["status"] == "exhausted":
                    conn.execute(
                        "UPDATE client_packages SET status='active' "
                        "WHERE id=?", (package["id"],))
                    self._refresh_package_status(conn, package["id"],
                                                 now.date())
            else:  # late / no-show: credits stay consumed, marked
                conn.execute(
                    "INSERT INTO credit_ledger(client_package_id, "
                    "client_id, delta, kind, appointment_id, note, "
                    "created_at) VALUES (?,?,?,?,?,?,?)",
                    (entry["client_package_id"], entry["client_id"], 0,
                     "forfeit", appt["id"],
                     "Credits forfeited (late/no-show)",
                     d.fmt_dt(now)))
        return refunded

    def cancel_appointment(self, appointment_id, reason="client",
                           now=None, promote_waitlist=True):
        now = self._now(now)
        d.require_choice(reason, d.CANCEL_REASONS, "reason")
        with self.store.transaction() as conn:
            appt = self._get(conn, "appointments", appointment_id,
                             "appointment")
            if appt["status"] != "booked":
                raise ConflictError(
                    f"Only a booked appointment can be cancelled "
                    f"(this one is {appt['status']}).")
            start = d.parse_datetime(appt["starts_at"])
            outcome = d.cancellation_outcome(
                start, now,
                self._setting_int(conn, "free_cancel_hours"), reason)
            fee = self._setting_int(conn, "late_cancel_fee_cents") \
                if outcome == "late" else 0
            refunded_credits = self._release_credits(
                conn, appt, outcome, now)
            settlement = self._settle_cancelled_invoice(
                conn, appt, fee, now)
            conn.execute(
                "UPDATE appointments SET status='cancelled', "
                "cancel_reason=?, cancel_outcome=?, cancelled_at=? "
                "WHERE id=?",
                (reason, outcome, d.fmt_dt(now), appointment_id))
            result = self._appointment_dict(
                conn, self._get(conn, "appointments", appointment_id,
                                "appointment"))
            result["outcome"] = outcome
            result["credits_refunded"] = refunded_credits
            result.update(settlement)
            result["promoted"] = None
            if promote_waitlist and start > now:
                result["promoted"] = self._promote_for_slot(
                    conn, start, appt["therapist_id"], appt["room_id"],
                    now)
            return result

    def mark_no_show(self, appointment_id, now=None):
        now = self._now(now)
        with self.store.transaction() as conn:
            appt = self._get(conn, "appointments", appointment_id,
                             "appointment")
            if appt["status"] != "booked":
                raise ConflictError(
                    f"Only a booked appointment can be a no-show "
                    f"(this one is {appt['status']}).")
            if now < d.parse_datetime(appt["starts_at"]):
                raise ConflictError(
                    "Cannot mark a no-show before the appointment "
                    "starts.")
            fee = self._setting_int(conn, "no_show_fee_cents")
            self._release_credits(conn, appt, "no_show", now)
            settlement = self._settle_cancelled_invoice(
                conn, appt, fee, now)
            conn.execute(
                "UPDATE appointments SET status='no_show', "
                "cancel_outcome='no_show', cancelled_at=? WHERE id=?",
                (d.fmt_dt(now), appointment_id))
            result = self._appointment_dict(
                conn, self._get(conn, "appointments", appointment_id,
                                "appointment"))
            result["outcome"] = "no_show"
            result["credits_refunded"] = 0
            result.update(settlement)
            return result

    # -------------------------------------------------------------- waitlist
    @staticmethod
    def _waitlist_dict(row):
        out = dict(row)
        out["use_credit"] = bool(out["use_credit"])
        return out

    def add_to_waitlist(self, client_id, service_id, earliest_at,
                        latest_at, preferred_therapist_id=None,
                        use_credit=False, partner_client_id=None,
                        now=None):
        now = self._now(now)
        earliest = d.parse_datetime(earliest_at, "earliest_at")
        latest = d.parse_datetime(latest_at, "latest_at")
        if latest < earliest:
            raise ValidationError(
                "latest_at must not precede earliest_at.")
        if latest < now:
            raise ValidationError("Waitlist window is already past.")
        use_credit = d.require_bool(use_credit, "use_credit")
        if partner_client_id is not None and \
                partner_client_id == client_id:
            raise ValidationError(
                "Partner client must differ from the client.")
        with self.store.transaction() as conn:
            client = self._client_dict(
                self._get(conn, "clients", client_id, "client"))
            service = self._service_dict(
                self._get(conn, "services", service_id, "service"))
            if not service["active"]:
                raise ConflictError(
                    f"Service {service['name']!r} is not active.")
            if partner_client_id is not None and \
                    not service["is_couples"]:
                raise ConflictError(
                    "A partner client is only for couples "
                    "treatments.")
            people = [client]
            if partner_client_id is not None:
                people.append(self._client_dict(self._get(
                    conn, "clients", partner_client_id, "client")))
            # Hopeless entries never join: inactive clients,
            # missing/expired consent, contraindications and
            # prenatal rules are all checked now (and again at
            # promotion, since they can change while waiting).
            for person in people:
                self._check_client_bookable(
                    conn, person, service, earliest.date())
            if preferred_therapist_id is not None:
                self._get(conn, "therapists", preferred_therapist_id,
                          "therapist")
            cur = conn.execute(
                "INSERT INTO waitlist(client_id, partner_client_id, "
                "service_id, preferred_therapist_id, earliest_at, "
                "latest_at, use_credit, status, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (client_id, partner_client_id, service_id,
                 preferred_therapist_id, d.fmt_dt(earliest),
                 d.fmt_dt(latest), int(use_credit), "waiting",
                 d.fmt_dt(now)))
            return self._waitlist_dict(self._get(
                conn, "waitlist", cur.lastrowid, "waitlist entry"))

    def list_waitlist(self, status="waiting"):
        with self.store.read() as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM waitlist ORDER BY id").fetchall()
            else:
                d.require_choice(status, d.WAITLIST_STATUSES, "status")
                rows = conn.execute(
                    "SELECT * FROM waitlist WHERE status=? ORDER BY id",
                    (status,)).fetchall()
            return [self._waitlist_dict(r) for r in rows]

    def cancel_waitlist_entry(self, entry_id, now=None):
        with self.store.transaction() as conn:
            entry = self._get(conn, "waitlist", entry_id,
                              "waitlist entry")
            if entry["status"] != "waiting":
                raise ConflictError(
                    f"Waitlist entry is {entry['status']}, not waiting.")
            conn.execute(
                "UPDATE waitlist SET status='cancelled' WHERE id=?",
                (entry_id,))
            return self._waitlist_dict(
                self._get(conn, "waitlist", entry_id, "waitlist entry"))

    def _promote_for_slot(self, conn, start, therapist_id, room_id,
                          now):
        """Offer a freed slot to the waitlist in order, skipping
        ineligible entries (they keep waiting). At most one booking.
        Runs inside the caller's transaction; a failed candidate
        attempt is rolled back to a savepoint."""
        entries = conn.execute(
            "SELECT * FROM waitlist WHERE status='waiting' AND "
            "earliest_at<=? AND latest_at>=? ORDER BY id",
            (d.fmt_dt(start), d.fmt_dt(start))).fetchall()
        for entry in entries:
            service = self._service_dict(
                self._get(conn, "services", entry["service_id"],
                          "service"))
            therapist_candidates = []
            if entry["preferred_therapist_id"]:
                therapist_candidates.append(
                    entry["preferred_therapist_id"])
            if therapist_id not in therapist_candidates:
                therapist_candidates.append(therapist_id)
            room_candidates = [room_id]
            if service["room_type"]:
                for row in conn.execute(
                        "SELECT id FROM rooms WHERE active=1 AND "
                        "room_type=? ORDER BY id",
                        (service["room_type"],)):
                    if row[0] not in room_candidates:
                        room_candidates.append(row[0])
            for cand_therapist in therapist_candidates:
                for cand_room in room_candidates:
                    if service["is_couples"]:
                        therapist2_candidates = [r[0] for r in
                            conn.execute(
                                "SELECT id FROM therapists WHERE "
                                "status='active' AND id!=? "
                                "ORDER BY id", (cand_therapist,))]
                    else:
                        therapist2_candidates = [None]
                    for therapist2_id in therapist2_candidates:
                        conn.execute("SAVEPOINT promote_attempt")
                        try:
                            booked = self._book(
                                conn, entry["client_id"],
                                entry["service_id"], cand_room,
                                cand_therapist, start,
                                therapist2_id=therapist2_id,
                                partner_client_id=entry[
                                    "partner_client_id"],
                                use_credit=bool(entry["use_credit"]),
                                notes="Promoted from waitlist",
                                now=now)
                        except Exception:
                            conn.execute(
                                "ROLLBACK TO SAVEPOINT "
                                "promote_attempt")
                            conn.execute(
                                "RELEASE SAVEPOINT promote_attempt")
                            continue
                        conn.execute(
                            "RELEASE SAVEPOINT promote_attempt")
                        conn.execute(
                            "UPDATE waitlist SET status='promoted', "
                            "promoted_appointment_id=? WHERE id=?",
                            (booked["id"], entry["id"]))
                        return {"waitlist_id": entry["id"],
                                "appointment_id": booked["id"],
                                "client_id": entry["client_id"]}
        return None

    def promote_waitlist(self, starts_at, therapist_id, room_id,
                         now=None):
        """Manually offer a specific slot to the waitlist."""
        now = self._now(now)
        start = d.parse_datetime(starts_at, "starts_at")
        with self.store.transaction() as conn:
            self._get(conn, "therapists", therapist_id, "therapist")
            self._get(conn, "rooms", room_id, "room")
            return self._promote_for_slot(conn, start, therapist_id,
                                          room_id, now)

    # ----------------------------------------------------------------- sweep
    def sweep_expired(self, now=None):
        """Expire packages, gift cards, and waitlist entries whose
        dates have passed. Idempotent."""
        now = self._now(now)
        today = d.fmt_date(now.date())
        result = {"packages_expired": 0, "credits_expired": 0,
                  "gift_cards_expired": 0, "gift_cents_expired": 0,
                  "waitlist_expired": 0}
        with self.store.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM client_packages WHERE status IN "
                "('active','exhausted') AND expires_on<?",
                (today,)).fetchall()
            for package in rows:
                balance = self._package_balance(conn, package["id"])
                if balance > 0:
                    conn.execute(
                        "INSERT INTO credit_ledger(client_package_id, "
                        "client_id, delta, kind, note, created_at) "
                        "VALUES (?,?,?,?,?,?)",
                        (package["id"], package["client_id"], -balance,
                         "expire", "Package expired", d.fmt_dt(now)))
                    result["credits_expired"] += balance
                conn.execute(
                    "UPDATE client_packages SET status='expired' "
                    "WHERE id=?", (package["id"],))
                result["packages_expired"] += 1
            cards = conn.execute(
                "SELECT * FROM gift_cards WHERE status IN "
                "('active','expired') AND expires_on!='' AND "
                "expires_on<? AND (status='active' OR "
                "balance_cents>0)", (today,)).fetchall()
            for card in cards:
                if card["balance_cents"] > 0:
                    conn.execute(
                        "INSERT INTO gift_card_ledger(gift_card_id, "
                        "delta_cents, kind, note, created_at) "
                        "VALUES (?,?,?,?,?)",
                        (card["id"], -card["balance_cents"], "expire",
                         "Gift card expired", d.fmt_dt(now)))
                    result["gift_cents_expired"] += \
                        card["balance_cents"]
                conn.execute(
                    "UPDATE gift_cards SET balance_cents=0, "
                    "status='expired' WHERE id=?", (card["id"],))
                result["gift_cards_expired"] += 1
            cur = conn.execute(
                "UPDATE waitlist SET status='expired' WHERE "
                "status='waiting' AND latest_at<?", (d.fmt_dt(now),))
            result["waitlist_expired"] = cur.rowcount
        return result

    # ------------------------------------------------------------------ seed
    def seed_demo(self, data, now=None):
        """Idempotent demo seed from a dict (see examples/demo-data.json).
        Existing records are matched by natural key and skipped."""
        now = self._now(now)
        if not isinstance(data, dict):
            raise ValidationError("Demo data must be an object.")
        created = {"rooms": 0, "therapists": 0, "services": 0,
                   "addons": 0, "package_plans": 0, "clients": 0,
                   "products": 0, "packages": 0, "gift_cards": 0,
                   "appointments": 0}
        skipped = 0
        if data.get("settings"):
            self.set_settings(data["settings"])
        room_ids = {}
        for room in data.get("rooms", []):
            existing = [r for r in self.list_rooms()
                        if r["name"] == room["name"]]
            if existing:
                room_ids[room["name"]] = existing[0]["id"]
                skipped += 1
            else:
                made = self.add_room(room["name"], room["room_type"],
                                     room.get("capacity", 1), now=now)
                room_ids[room["name"]] = made["id"]
                created["rooms"] += 1
        therapist_ids = {}
        for therapist in data.get("therapists", []):
            existing = [t for t in self.list_therapists()
                        if t["name"] == therapist["name"]]
            if existing:
                therapist_ids[therapist["name"]] = existing[0]["id"]
                skipped += 1
                continue
            made = self.add_therapist(
                therapist["name"], therapist.get("specialties"),
                email=therapist.get("email", ""),
                phone=therapist.get("phone", ""),
                availability=therapist.get("availability"),
                per_treatment_fee_cents=therapist.get(
                    "per_treatment_fee_cents", 0),
                revenue_share_bps=therapist.get("revenue_share_bps", 0),
                now=now)
            therapist_ids[therapist["name"]] = made["id"]
            created["therapists"] += 1
            for cert in therapist.get("certifications", []):
                self.add_certification(
                    made["id"], cert["name"],
                    issued_on=cert.get("issued_on", ""),
                    expires_on=cert.get("expires_on", ""),
                    cert_type=cert.get("cert_type", ""), now=now)
        service_ids = {}
        for service in data.get("services", []):
            existing = [s for s in self.list_services()
                        if s["name"] == service["name"]]
            if existing:
                service_ids[service["name"]] = existing[0]["id"]
                skipped += 1
                continue
            kwargs = {k: v for k, v in service.items() if k != "name"}
            made = self.add_service(service["name"], now=now, **kwargs)
            service_ids[service["name"]] = made["id"]
            created["services"] += 1
        addon_ids = {}
        for addon in data.get("addons", []):
            existing = [a for a in self.list_addons()
                        if a["name"] == addon["name"]]
            if existing:
                addon_ids[addon["name"]] = existing[0]["id"]
                skipped += 1
                continue
            kwargs = {k: v for k, v in addon.items() if k != "name"}
            made = self.add_addon(addon["name"], now=now, **kwargs)
            addon_ids[addon["name"]] = made["id"]
            created["addons"] += 1
        plan_ids = {}
        for plan in data.get("package_plans", []):
            existing = [p for p in self.list_package_plans()
                        if p["name"] == plan["name"]]
            if existing:
                plan_ids[plan["name"]] = existing[0]["id"]
                skipped += 1
                continue
            kwargs = {k: v for k, v in plan.items() if k != "name"}
            made = self.add_package_plan(plan["name"], now=now, **kwargs)
            plan_ids[plan["name"]] = made["id"]
            created["package_plans"] += 1
        client_ids = {}
        for client in data.get("clients", []):
            existing = [c for c in self.list_clients()
                        if c["name"] == client["name"]]
            if existing:
                client_ids[client["name"]] = existing[0]["id"]
                skipped += 1
                continue
            kwargs = {k: v for k, v in client.items() if k != "name"}
            made = self.add_client(client["name"], now=now, **kwargs)
            client_ids[client["name"]] = made["id"]
            created["clients"] += 1
        for product in data.get("products", []):
            if any(p["sku"] == product["sku"]
                   for p in self.list_products()):
                skipped += 1
                continue
            kwargs = {k: v for k, v in product.items()
                      if k not in ("sku", "name")}
            self.add_product(product["sku"], product["name"], now=now,
                             **kwargs)
            created["products"] += 1
        for enrollment in data.get("enrollments", []):
            client_id = client_ids[enrollment["client"]]
            plan_id = plan_ids[enrollment["plan"]]
            if any(p["plan_id"] == plan_id
                   for p in self.list_packages(client_id=client_id)):
                skipped += 1
                continue
            self.purchase_package(client_id, plan_id, now=now)
            created["packages"] += 1
        for card in data.get("gift_cards", []):
            try:
                self.get_gift_card(code=card["code"])
                skipped += 1
            except NotFoundError:
                self.issue_gift_card(
                    card["amount_cents"], code=card["code"],
                    expires_on=card.get("expires_on", ""),
                    recipient_name=card.get("recipient_name", ""),
                    now=now)
                created["gift_cards"] += 1
        for appt in data.get("appointments", []):
            start = (now + timedelta(days=appt.get("days_ahead", 1))
                     ).replace(hour=appt.get("hour", 10),
                               minute=appt.get("minute", 0), second=0)
            client_id = client_ids[appt["client"]]
            if any(a["client_id"] == client_id
                   and a["service_id"] == service_ids[appt["service"]]
                   and a["room_id"] == room_ids[appt["room"]]
                   and a["therapist_id"]
                   == therapist_ids[appt["therapist"]]
                   for a in self.list_appointments()):
                skipped += 1
                continue
            self.book_appointment(
                client_id, service_ids[appt["service"]],
                room_ids[appt["room"]],
                therapist_ids[appt["therapist"]], start,
                therapist2_id=therapist_ids.get(appt.get("therapist2")),
                partner_client_id=client_ids.get(appt.get("partner")),
                addon_ids=[addon_ids[a] for a in appt.get("addons", [])],
                use_credit=appt.get("use_credit", False), now=now)
            created["appointments"] += 1
        return {"created": created, "skipped": skipped}
