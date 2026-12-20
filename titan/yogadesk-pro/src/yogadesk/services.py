"""Business logic for YogaDesk Pro.

Every mutating method runs inside ``Store.write()`` (BEGIN IMMEDIATE)
including its validation reads, so concurrent terminals cannot
double-spend a credit, overbook a reformer room, or double-pay an
invoice. Money is integer cents; prices are net of tax and invoices
add the configured tax rate on top with exact round-half-up math.
"""
from __future__ import annotations

import functools
from datetime import date, datetime, time, timedelta

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


def _mutating(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.store.write():
            return method(self, *args, **kwargs)
    return wrapper


class YogaService:
    def __init__(self, store_or_path="yogadesk.db", clock=None):
        self.store = store_or_path if isinstance(store_or_path, Store) \
            else Store(store_or_path)
        self._clock = clock or datetime.now

    def close(self):
        self.store.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # ------------------------------------------------------------ basics
    def _now(self, now=None):
        # The clock path is validated exactly like an explicit now:
        # a timezone-aware clock must not leak offsets into storage.
        value = self._clock() if now is None else now
        return d.parse_datetime(value, "now")

    def _today(self, today=None):
        if today is None:
            return self._now().date()
        if isinstance(today, datetime):
            return today.date()
        return d.parse_date(today, "today")

    def _setting_int(self, key):
        return int(self.store.settings()[key])

    def _get(self, table, row_id, label):
        d.require_positive_int(row_id, f"{label}_id")
        row = self.store.one(f"SELECT * FROM {table} WHERE id = ?",
                             (row_id,))
        if row is None:
            raise NotFoundError(f"No {label} with id {row_id}.")
        return row

    def get_settings(self):
        return self.store.settings()

    @_mutating
    def update_settings(self, values):
        if not isinstance(values, dict) or not values:
            raise ValidationError("Provide at least one setting.")
        cleaned = {k: d.validate_setting(k, v) for k, v in values.items()}
        merged = dict(self.store.settings(), **cleaned)
        if d.parse_time(merged["open_time"]) >= \
                d.parse_time(merged["close_time"]):
            raise ValidationError("open_time must be before close_time.")
        for key, value in cleaned.items():
            self.store.conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value))
        return self.get_settings()

    # ------------------------------------------------------------ members
    def _validate_member(self, f, today):
        f["name"] = d.require_text(f.get("name"), "name", 200)
        f["email"] = d.validate_email(f.get("email", ""))
        f["phone"] = d.validate_phone(f.get("phone", ""))
        f["birthdate"] = d.optional_date(f.get("birthdate", ""),
                                         "birthdate")
        if f["birthdate"]:
            born = d.parse_date(f["birthdate"])
            if born > today:
                raise ValidationError("birthdate cannot be in the future.")
            if d.age_on(born, today) > 120:
                raise ValidationError("birthdate is implausible (>120y).")
        f["level"] = d.require_choice(f.get("level", "beginner"),
                                      d.LEVELS, "level")
        f["status"] = d.require_choice(f.get("status", "active"),
                                       d.MEMBER_STATUSES, "status")
        f["health_flag"] = int(d.require_bool(f.get("health_flag", False),
                                              "health_flag"))
        f["health_notes"] = d.optional_text(f.get("health_notes", ""),
                                            "health_notes")
        if f["health_flag"] and not f["health_notes"]:
            raise ValidationError(
                "health_notes are required when health_flag is set, so "
                "the instructor knows what to adapt.")
        f["waiver_signed"] = int(d.require_bool(
            f.get("waiver_signed", False), "waiver_signed"))
        f["waiver_expires"] = d.optional_date(
            f.get("waiver_expires", ""), "waiver_expires")
        if f["waiver_expires"] and not f["waiver_signed"]:
            raise ValidationError(
                "waiver_expires needs waiver_signed to be set.")
        f["guardian_name"] = d.optional_text(f.get("guardian_name", ""),
                                             "guardian_name", 200)
        f["guardian_email"] = d.validate_email(
            f.get("guardian_email", ""), "guardian_email")
        f["guardian_phone"] = d.validate_phone(
            f.get("guardian_phone", ""), "guardian_phone")
        f["emergency_name"] = d.optional_text(
            f.get("emergency_name", ""), "emergency_name", 200)
        f["emergency_phone"] = d.validate_phone(
            f.get("emergency_phone", ""), "emergency_phone")
        if bool(f["emergency_name"]) != bool(f["emergency_phone"]):
            raise ValidationError(
                "Emergency contact needs both a name and a phone.")
        f["joined_on"] = d.optional_date(f.get("joined_on", ""),
                                         "joined_on") or today.isoformat()
        f["notes"] = d.optional_text(f.get("notes", ""), "notes")
        if f["birthdate"] and d.age_on(f["birthdate"], today) < 18:
            if not f["guardian_name"] or not f["guardian_phone"]:
                raise ValidationError(
                    "A minor member needs a guardian name and phone.")
        return f

    def _check_duplicate_member(self, f, exclude_id=0):
        if not f["email"] and not f["phone"]:
            return
        for row in self.store.all(
                "SELECT id, name, email, phone FROM members "
                "WHERE id != ?", (exclude_id,)):
            same_name = row["name"].strip().lower() == f["name"].lower()
            same_contact = (f["email"] and row["email"] == f["email"]) \
                or (f["phone"] and row["phone"] == f["phone"])
            if same_name and same_contact:
                raise ConflictError(
                    f"Member {f['name']!r} with that contact already "
                    f"exists (id {row['id']}).")

    @_mutating
    def add_member(self, name, today=None, **kwargs):
        fields = self._validate_member(
            dict(kwargs, name=name), self._today(today))
        self._check_duplicate_member(fields)
        cols = [c for c in fields]
        cur = self.store.conn.execute(
            f"INSERT INTO members ({', '.join(cols)}, created_at) "
            f"VALUES ({', '.join('?' for _ in cols)}, ?)",
            [fields[c] for c in cols] +
            [self._now().isoformat(timespec="seconds")])
        return self.get_member(cur.lastrowid)

    def get_member(self, member_id):
        return self._get("members", member_id, "member")

    @_mutating
    def update_member(self, member_id, today=None, **fields):
        current = self.get_member(member_id)
        allowed = {k for k in current if k not in ("id", "created_at")}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown member fields: {sorted(unknown)}.")
        merged = dict(current, **fields)
        merged = self._validate_member(merged, self._today(today))
        self._check_duplicate_member(merged, exclude_id=member_id)
        cols = [c for c in merged if c not in ("id", "created_at")]
        self.store.conn.execute(
            f"UPDATE members SET {', '.join(c + ' = ?' for c in cols)} "
            "WHERE id = ?", [merged[c] for c in cols] + [member_id])
        return self.get_member(member_id)

    def list_members(self, status=None, level=None, search=None):
        sql = "SELECT * FROM members WHERE 1 = 1"
        params = []
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.MEMBER_STATUSES,
                                           "status"))
        if level:
            sql += " AND level = ?"
            params.append(d.require_choice(level, d.LEVELS, "level"))
        if search:
            sql += " AND (lower(name) LIKE ? OR lower(email) LIKE ?)"
            needle = f"%{str(search).strip().lower()}%"
            params += [needle, needle]
        return self.store.all(sql + " ORDER BY name, id", params)

    def waiver_valid_on(self, member, on_date):
        if not member["waiver_signed"]:
            return False
        if member["waiver_expires"] and \
                d.parse_date(member["waiver_expires"]) < on_date:
            return False
        return True

    # -------------------------------------------------------- instructors
    def _instructor_view(self, row):
        view = dict(row)
        view["specialties"] = [r["specialty"] for r in self.store.all(
            "SELECT specialty FROM instructor_specialties "
            "WHERE instructor_id = ? ORDER BY specialty", (row["id"],))]
        view["certifications"] = self.store.all(
            "SELECT * FROM instructor_certs WHERE instructor_id = ? "
            "ORDER BY expires_on, id", (row["id"],))
        view["availability"] = self.store.all(
            "SELECT * FROM instructor_availability "
            "WHERE instructor_id = ? ORDER BY weekday, start_time",
            (row["id"],))
        return view

    def get_instructor(self, instructor_id):
        return self._instructor_view(
            self._get("instructors", instructor_id, "instructor"))

    def _validate_instructor(self, f):
        f["name"] = d.require_text(f.get("name"), "name", 200)
        f["email"] = d.validate_email(f.get("email", ""))
        f["phone"] = d.validate_phone(f.get("phone", ""))
        f["active"] = int(d.require_bool(f.get("active", True), "active"))
        f["pay_per_class_cents"] = d.require_nonnegative_int(
            f.get("pay_per_class_cents", 0), "pay_per_class_cents")
        f["pay_percent_bps"] = d.require_nonnegative_int(
            f.get("pay_percent_bps", 0), "pay_percent_bps")
        if f["pay_percent_bps"] > 10000:
            raise ValidationError(
                "pay_percent_bps cannot exceed 10000 (100%).")
        f["notes"] = d.optional_text(f.get("notes", ""), "notes")
        return f

    @staticmethod
    def _validate_specialties(specialties):
        if isinstance(specialties, str):
            specialties = [s for s in specialties.split(",") if s.strip()]
        if not specialties:
            raise ValidationError(
                "An instructor needs at least one specialty.")
        cleaned = []
        for item in specialties:
            choice = d.require_choice(item, d.SPECIALTIES, "specialty")
            if choice not in cleaned:
                cleaned.append(choice)
        return cleaned

    @_mutating
    def add_instructor(self, name, specialties, **kwargs):
        fields = self._validate_instructor(dict(kwargs, name=name))
        specs = self._validate_specialties(specialties)
        cols = list(fields)
        cur = self.store.conn.execute(
            f"INSERT INTO instructors ({', '.join(cols)}, created_at) "
            f"VALUES ({', '.join('?' for _ in cols)}, ?)",
            [fields[c] for c in cols] +
            [self._now().isoformat(timespec="seconds")])
        instructor_id = cur.lastrowid
        for spec in specs:
            self.store.conn.execute(
                "INSERT INTO instructor_specialties VALUES (?, ?)",
                (instructor_id, spec))
        return self.get_instructor(instructor_id)

    @_mutating
    def update_instructor(self, instructor_id, specialties=None, **fields):
        current = self._get("instructors", instructor_id, "instructor")
        allowed = {k for k in current if k not in ("id", "created_at")}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown instructor fields: {sorted(unknown)}.")
        merged = self._validate_instructor(dict(current, **fields))
        cols = [c for c in merged if c not in ("id", "created_at")]
        self.store.conn.execute(
            f"UPDATE instructors SET "
            f"{', '.join(c + ' = ?' for c in cols)} WHERE id = ?",
            [merged[c] for c in cols] + [instructor_id])
        if specialties is not None:
            specs = self._validate_specialties(specialties)
            self.store.conn.execute(
                "DELETE FROM instructor_specialties "
                "WHERE instructor_id = ?", (instructor_id,))
            for spec in specs:
                self.store.conn.execute(
                    "INSERT INTO instructor_specialties VALUES (?, ?)",
                    (instructor_id, spec))
        return self.get_instructor(instructor_id)

    def list_instructors(self, active_only=False, specialty=None):
        sql = "SELECT * FROM instructors WHERE 1 = 1"
        params = []
        if active_only:
            sql += " AND active = 1"
        if specialty:
            sql += (" AND id IN (SELECT instructor_id FROM "
                    "instructor_specialties WHERE specialty = ?)")
            params.append(d.require_choice(specialty, d.SPECIALTIES,
                                           "specialty"))
        return [self._instructor_view(r) for r in self.store.all(
            sql + " ORDER BY name, id", params)]

    @_mutating
    def add_certification(self, instructor_id, name, issued_on="",
                          expires_on=""):
        self._get("instructors", instructor_id, "instructor")
        name = d.require_text(name, "name", 200)
        issued = d.optional_date(issued_on, "issued_on")
        expires = d.optional_date(expires_on, "expires_on")
        if issued and expires and expires < issued:
            raise ValidationError(
                "Certification expiry is before its issue date.")
        cur = self.store.conn.execute(
            "INSERT INTO instructor_certs"
            "(instructor_id, name, issued_on, expires_on) "
            "VALUES (?, ?, ?, ?)", (instructor_id, name, issued, expires))
        return self.store.one(
            "SELECT * FROM instructor_certs WHERE id = ?",
            (cur.lastrowid,))

    @_mutating
    def remove_certification(self, cert_id):
        self._get("instructor_certs", cert_id, "certification")
        self.store.conn.execute(
            "DELETE FROM instructor_certs WHERE id = ?", (cert_id,))
        return {"removed_certification_id": cert_id}

    @_mutating
    def set_availability(self, instructor_id, windows):
        """Replace weekly availability. Empty list = no restriction."""
        self._get("instructors", instructor_id, "instructor")
        cleaned = []
        for window in windows or []:
            weekday = window.get("weekday")
            if isinstance(weekday, str):
                name = weekday.strip().lower()
                if name not in d.WEEKDAY_NAMES:
                    raise ValidationError(f"Unknown weekday {weekday!r}.")
                weekday = d.WEEKDAY_NAMES.index(name)
            d.require_int(weekday, "weekday")
            if not 0 <= weekday <= 6:
                raise ValidationError("weekday must be 0 (Mon) .. 6 (Sun).")
            start = d.parse_time(window.get("start_time"), "start_time")
            end = d.parse_time(window.get("end_time"), "end_time")
            if end <= start:
                raise ValidationError(
                    "Availability end_time must be after start_time.")
            cleaned.append((weekday, d.format_time(start),
                            d.format_time(end)))
        for i, a in enumerate(cleaned):
            for b in cleaned[i + 1:]:
                if a[0] == b[0] and a[1] < b[2] and b[1] < a[2]:
                    raise ValidationError(
                        "Availability windows overlap on the same day.")
        self.store.conn.execute(
            "DELETE FROM instructor_availability "
            "WHERE instructor_id = ?", (instructor_id,))
        for weekday, start, end in cleaned:
            self.store.conn.execute(
                "INSERT INTO instructor_availability"
                "(instructor_id, weekday, start_time, end_time) "
                "VALUES (?, ?, ?, ?)",
                (instructor_id, weekday, start, end))
        return self.get_instructor(instructor_id)

    def _check_availability(self, instructor_id, starts_at, ends_at):
        windows = self.store.all(
            "SELECT * FROM instructor_availability "
            "WHERE instructor_id = ?", (instructor_id,))
        if not windows:
            return
        for w in windows:
            if w["weekday"] != starts_at.weekday():
                continue
            if d.parse_time(w["start_time"]) <= starts_at.time() and \
                    ends_at.time() <= d.parse_time(w["end_time"]) and \
                    ends_at.date() == starts_at.date():
                return
        raise ConflictError(
            "Instructor is not available at that time "
            f"({d.WEEKDAY_NAMES[starts_at.weekday()]} "
            f"{starts_at.strftime('%H:%M')}-"
            f"{ends_at.strftime('%H:%M')}).")

    def _has_valid_cert(self, instructor_id, keyword, on_date):
        """Strict certification match (prenatal safety rule).

        The keyword must appear as a whole word (or the spaced
        "pre natal" form) in the normalized name, a name carrying a
        negation/revocation marker never counts, and the certificate
        must carry both an issue date on/before the class date and
        an expiry date on/after it. A no-expiry certificate is not
        accepted for this liability-bearing rule.
        """
        negations = {"not", "no", "non", "revoked", "expired",
                     "invalid", "suspended", "withdrawn"}
        for cert in self.store.all(
                "SELECT * FROM instructor_certs "
                "WHERE instructor_id = ?", (instructor_id,)):
            normalized = cert["name"].lower()
            for ch in "-_/.,()":
                normalized = normalized.replace(ch, " ")
            tokens = normalized.split()
            if negations.intersection(tokens):
                continue
            if keyword not in tokens and \
                    " ".join(tokens).find("pre natal") < 0:
                continue
            if not cert["issued_on"] or not cert["expires_on"]:
                continue
            if d.parse_date(cert["issued_on"]) > on_date:
                continue
            if d.parse_date(cert["expires_on"]) < on_date:
                continue
            return True
        return False

    # -------------------------------------------------------------- rooms
    def _validate_room(self, f):
        f["name"] = d.require_text(f.get("name"), "name", 200)
        f["capacity"] = d.require_positive_int(f.get("capacity"),
                                               "capacity")
        for key in ("mats", "reformers", "aerial_rigs"):
            f[key] = d.require_nonnegative_int(f.get(key, 0), key)
        f["heated"] = int(d.require_bool(f.get("heated", False), "heated"))
        f["active"] = int(d.require_bool(f.get("active", True), "active"))
        f["notes"] = d.optional_text(f.get("notes", ""), "notes")
        return f

    @_mutating
    def add_room(self, name, capacity, **kwargs):
        fields = self._validate_room(
            dict(kwargs, name=name, capacity=capacity))
        if self.store.one(
                "SELECT id FROM rooms WHERE lower(name) = lower(?)",
                (fields["name"],)):
            raise ConflictError(
                f"A room named {fields['name']!r} already exists.")
        cols = list(fields)
        cur = self.store.conn.execute(
            f"INSERT INTO rooms ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' for _ in cols)})",
            [fields[c] for c in cols])
        return self.get_room(cur.lastrowid)

    def get_room(self, room_id):
        return self._get("rooms", room_id, "room")

    @_mutating
    def update_room(self, room_id, **fields):
        current = self.get_room(room_id)
        unknown = set(fields) - {k for k in current if k != "id"}
        if unknown:
            raise ValidationError(f"Unknown room fields: {sorted(unknown)}.")
        merged = self._validate_room(dict(current, **fields))
        clash = self.store.one(
            "SELECT id FROM rooms WHERE lower(name) = lower(?) "
            "AND id != ?", (merged["name"], room_id))
        if clash:
            raise ConflictError(
                f"A room named {merged['name']!r} already exists.")
        cols = [c for c in merged if c != "id"]
        self.store.conn.execute(
            f"UPDATE rooms SET {', '.join(c + ' = ?' for c in cols)} "
            "WHERE id = ?", [merged[c] for c in cols] + [room_id])
        return self.get_room(room_id)

    def list_rooms(self, active_only=False):
        sql = "SELECT * FROM rooms"
        if active_only:
            sql += " WHERE active = 1"
        return self.store.all(sql + " ORDER BY name, id")

    # -------------------------------------------------------------- plans
    def _validate_plan(self, f):
        f["name"] = d.require_text(f.get("name"), "name", 200)
        f["kind"] = d.require_choice(f.get("kind"), d.PLAN_KINDS, "kind")
        f["price_cents"] = d.require_nonnegative_int(
            f.get("price_cents"), "price_cents")
        f["credits_included"] = d.require_nonnegative_int(
            f.get("credits_included", 0), "credits_included")
        f["validity_days"] = d.require_positive_int(
            f.get("validity_days", 30), "validity_days")
        if f["validity_days"] > 3650:
            raise ValidationError("validity_days cannot exceed 3650.")
        f["specialty_restriction"] = d.optional_choice(
            f.get("specialty_restriction", ""), d.SPECIALTIES,
            "specialty_restriction")
        f["level_restriction"] = d.optional_choice(
            f.get("level_restriction", ""), d.LEVELS, "level_restriction")
        f["max_freeze_days"] = d.require_nonnegative_int(
            f.get("max_freeze_days", 0), "max_freeze_days")
        if f["max_freeze_days"] > 365:
            raise ValidationError("max_freeze_days cannot exceed 365.")
        f["active"] = int(d.require_bool(f.get("active", True), "active"))
        f["description"] = d.optional_text(f.get("description", ""),
                                           "description")
        if f["kind"] == "unlimited" and f["credits_included"]:
            raise ValidationError(
                "An unlimited plan must not carry credits.")
        if f["kind"] in ("pack", "intro") and not f["credits_included"]:
            raise ValidationError(
                f"A {f['kind']} plan needs credits_included > 0.")
        if f["kind"] == "drop_in" and f["credits_included"] not in (0, 1):
            raise ValidationError(
                "A drop_in plan carries exactly one credit.")
        if f["kind"] == "drop_in":
            f["credits_included"] = 1
        return f

    @_mutating
    def add_plan(self, name, kind, price_cents, **kwargs):
        fields = self._validate_plan(
            dict(kwargs, name=name, kind=kind, price_cents=price_cents))
        cols = list(fields)
        cur = self.store.conn.execute(
            f"INSERT INTO plans ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' for _ in cols)})",
            [fields[c] for c in cols])
        return self.get_plan(cur.lastrowid)

    def get_plan(self, plan_id):
        return self._get("plans", plan_id, "plan")

    @_mutating
    def update_plan(self, plan_id, **fields):
        current = self.get_plan(plan_id)
        unknown = set(fields) - {k for k in current if k != "id"}
        if unknown:
            raise ValidationError(f"Unknown plan fields: {sorted(unknown)}.")
        merged = self._validate_plan(dict(current, **fields))
        if merged["kind"] != current["kind"] and self.store.one(
                "SELECT id FROM memberships WHERE plan_id = ?",
                (plan_id,)):
            # Kind is identity: changing it would erase e.g. the
            # one-intro-per-member history of existing memberships.
            # Other terms are snapshotted per membership, so price /
            # credits / freeze edits remain safe for future sales.
            raise ConflictError(
                "A plan with existing memberships cannot change "
                "kind; create a new plan instead.")
        cols = [c for c in merged if c != "id"]
        self.store.conn.execute(
            f"UPDATE plans SET {', '.join(c + ' = ?' for c in cols)} "
            "WHERE id = ?", [merged[c] for c in cols] + [plan_id])
        return self.get_plan(plan_id)

    def list_plans(self, active_only=False, kind=None):
        sql = "SELECT * FROM plans WHERE 1 = 1"
        params = []
        if active_only:
            sql += " AND active = 1"
        if kind:
            sql += " AND kind = ?"
            params.append(d.require_choice(kind, d.PLAN_KINDS, "kind"))
        return self.store.all(sql + " ORDER BY kind, name, id", params)

    # ----------------------------------------------------- invoices/money
    def _insert_invoice(self, member_id, kind, description,
                        subtotal_cents, issued_on, due_on="",
                        membership_id=None, tax_rate_bps=None):
        if tax_rate_bps is None:
            tax_rate_bps = self._setting_int("tax_rate_bps")
        tax = d.tax_cents(subtotal_cents, tax_rate_bps)
        total = subtotal_cents + tax
        # A zero-total invoice is settled by construction; leaving it
        # "open" would trap it (unpayable, un-write-off-able).
        status = "paid" if total == 0 else "open"
        cur = self.store.conn.execute(
            "INSERT INTO invoices(member_id, kind, description, "
            "subtotal_cents, tax_rate_bps, tax_cents, total_cents, "
            "status, issued_on, due_on, membership_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (member_id, kind, description, subtotal_cents, tax_rate_bps,
             tax, total, status, issued_on, due_on, membership_id,
             self._now().isoformat(timespec="seconds")))
        return cur.lastrowid

    @_mutating
    def create_invoice(self, member_id, subtotal_cents, kind="other",
                       description="", issued_on=None, due_on="",
                       tax_rate_bps=None):
        if member_id is not None:
            self.get_member(member_id)
        kind = d.require_choice(kind, d.INVOICE_KINDS, "kind")
        subtotal_cents = d.require_nonnegative_int(subtotal_cents,
                                                   "subtotal_cents")
        issued = self._today(issued_on).isoformat()
        if issued > self._today().isoformat():
            raise ValidationError("issued_on cannot be in the future.")
        due = d.optional_date(due_on, "due_on")
        if due and due < issued:
            raise ValidationError("due_on is before issued_on.")
        if tax_rate_bps is not None:
            d.tax_cents(0, tax_rate_bps)  # validates range/type
        invoice_id = self._insert_invoice(
            member_id, kind, d.optional_text(description, "description"),
            subtotal_cents, issued, due, tax_rate_bps=tax_rate_bps)
        return self.get_invoice(invoice_id)

    def _invoice_totals(self, invoice_id):
        rows = self.store.all(
            "SELECT kind, COALESCE(SUM(amount_cents), 0) AS total "
            "FROM payments WHERE invoice_id = ? GROUP BY kind",
            (invoice_id,))
        totals = {r["kind"]: r["total"] for r in rows}
        cash_paid = totals.get("payment", 0)
        refunded = totals.get("refund", 0)
        deposit_applied = totals.get("deposit_applied", 0)
        settled = cash_paid - refunded + deposit_applied
        return {"cash_paid_cents": cash_paid, "refunded_cents": refunded,
                "deposit_applied_cents": deposit_applied,
                "settled_cents": settled,
                "refundable_cents": cash_paid - refunded}

    def get_invoice(self, invoice_id):
        row = self._get("invoices", invoice_id, "invoice")
        totals = self._invoice_totals(invoice_id)
        row.update(totals)
        row["balance_cents"] = row["total_cents"] - totals["settled_cents"] \
            if row["status"] in ("open", "paid") else 0
        return row

    def list_invoices(self, member_id=None, status=None, kind=None):
        sql = "SELECT id FROM invoices WHERE 1 = 1"
        params = []
        if member_id is not None:
            sql += " AND member_id = ?"
            params.append(member_id)
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.INVOICE_STATUSES,
                                           "status"))
        if kind:
            sql += " AND kind = ?"
            params.append(d.require_choice(kind, d.INVOICE_KINDS, "kind"))
        return [self.get_invoice(r["id"]) for r in self.store.all(
            sql + " ORDER BY issued_on, id", params)]

    def _refresh_invoice_status(self, invoice_id):
        invoice = self._get("invoices", invoice_id, "invoice")
        if invoice["status"] in ("void", "written_off"):
            return
        settled = self._invoice_totals(invoice_id)["settled_cents"]
        status = "paid" if settled >= invoice["total_cents"] else "open"
        self.store.conn.execute(
            "UPDATE invoices SET status = ? WHERE id = ?",
            (status, invoice_id))

    def _validate_payment_date(self, invoice, paid_on):
        """paid_on must lie in [issued_on, today].

        The upper bound extends to issued_on itself so a fee invoice
        issued for a simulated/future-dated event can still be paid
        on its issue date; a payment dated years out is refused.
        """
        paid = self._today(paid_on)
        issued = d.parse_date(invoice["issued_on"])
        if paid < issued:
            raise ValidationError(
                f"paid_on {paid} is before the invoice issue date "
                f"{issued}.")
        if paid > max(self._today(), issued):
            raise ValidationError(
                f"paid_on {paid} is in the future.")
        return paid.isoformat()

    @_mutating
    def record_payment(self, invoice_id, amount_cents, method="cash",
                       paid_on=None, note=""):
        invoice = self.get_invoice(invoice_id)
        amount_cents = d.require_positive_int(amount_cents, "amount_cents")
        method = d.require_choice(method, d.PAYMENT_METHODS, "method")
        if invoice["status"] in ("void", "written_off"):
            raise ConflictError(
                f"A {invoice['status']} invoice cannot take payments.")
        if amount_cents > invoice["balance_cents"]:
            raise ConflictError(
                f"Payment {amount_cents} exceeds the open balance "
                f"{invoice['balance_cents']} (overpayment rejected).")
        cur = self.store.conn.execute(
            "INSERT INTO payments(invoice_id, kind, method, "
            "amount_cents, paid_on, note, created_at) "
            "VALUES (?, 'payment', ?, ?, ?, ?, ?)",
            (invoice_id, method, amount_cents,
             self._validate_payment_date(invoice, paid_on),
             d.optional_text(note, "note"),
             self._now().isoformat(timespec="seconds")))
        self._refresh_invoice_status(invoice_id)
        return {"payment_id": cur.lastrowid,
                "invoice": self.get_invoice(invoice_id)}

    @_mutating
    def refund_payment(self, invoice_id, amount_cents, method="cash",
                       paid_on=None, note=""):
        invoice = self.get_invoice(invoice_id)
        amount_cents = d.require_positive_int(amount_cents, "amount_cents")
        method = d.require_choice(method, d.PAYMENT_METHODS, "method")
        if invoice["status"] == "void":
            raise ConflictError("A void invoice cannot be refunded.")
        # A written-off invoice may still hold cash actually paid;
        # that cash must remain refundable (status stays written_off).
        if amount_cents > invoice["refundable_cents"]:
            raise ConflictError(
                f"Refund {amount_cents} exceeds cash actually paid "
                f"({invoice['refundable_cents']}); deposit-applied "
                "amounts are not refundable in cash.")
        cur = self.store.conn.execute(
            "INSERT INTO payments(invoice_id, kind, method, "
            "amount_cents, paid_on, note, created_at) "
            "VALUES (?, 'refund', ?, ?, ?, ?, ?)",
            (invoice_id, method, amount_cents,
             self._validate_payment_date(invoice, paid_on),
             d.optional_text(note, "note"),
             self._now().isoformat(timespec="seconds")))
        self._refresh_invoice_status(invoice_id)
        return {"payment_id": cur.lastrowid,
                "invoice": self.get_invoice(invoice_id)}

    @_mutating
    def void_invoice(self, invoice_id):
        invoice = self.get_invoice(invoice_id)
        if invoice["status"] == "void":
            return invoice
        if invoice["settled_cents"] > 0:
            raise ConflictError(
                "Only an unpaid invoice can be voided; refund or "
                "write off the remainder instead.")
        # Voiding must not orphan a live entitlement: the invoice
        # lifecycle and the entitlement lifecycle move together.
        # Cancel the membership/ticket/private/rental first (those
        # flows settle their own invoices), then void.
        blockers = (
            ("SELECT id FROM memberships WHERE invoice_id = ? "
             "AND status IN ('active', 'frozen')",
             "a live membership"),
            ("SELECT id FROM workshop_tickets WHERE invoice_id = ? "
             "AND status = 'sold'", "a sold workshop ticket"),
            ("SELECT id FROM sales WHERE invoice_id = ?",
             "a retail sale (goods already handed over)"),
            ("SELECT id FROM private_sessions WHERE invoice_id = ? "
             "AND status IN ('scheduled', 'completed')",
             "a live private session"),
            ("SELECT id FROM rentals WHERE rental_invoice_id = ? "
             "AND status = 'active'", "an active prop rental"),
        )
        for sql, label in blockers:
            if self.store.one(sql, (invoice_id,)):
                raise ConflictError(
                    f"Invoice {invoice_id} pays for {label}; cancel "
                    "that first instead of voiding the invoice out "
                    "from under it.")
        self.store.conn.execute(
            "UPDATE invoices SET status = 'void' WHERE id = ?",
            (invoice_id,))
        return self.get_invoice(invoice_id)

    @_mutating
    def write_off_invoice(self, invoice_id):
        invoice = self.get_invoice(invoice_id)
        if invoice["status"] in ("void", "written_off"):
            raise ConflictError(
                f"Invoice is already {invoice['status']}.")
        if invoice["balance_cents"] <= 0:
            raise ConflictError("Nothing to write off; invoice is settled.")
        self.store.conn.execute(
            "UPDATE invoices SET status = 'written_off' WHERE id = ?",
            (invoice_id,))
        return self.get_invoice(invoice_id)

    def member_balance(self, member_id):
        self.get_member(member_id)
        invoices = self.list_invoices(member_id=member_id)
        open_invoices = [i for i in invoices if i["status"] == "open"]
        return {
            "member_id": member_id,
            "balance_cents": sum(i["balance_cents"] for i in open_invoices),
            "open_invoice_count": len(open_invoices),
            "total_paid_cents": sum(i["cash_paid_cents"] -
                                    i["refunded_cents"] for i in invoices),
            "refundable_cents": sum(
                i["refundable_cents"] for i in invoices
                if i["status"] in ("open", "paid", "written_off")),
        }

    # -------------------------------------------------------- memberships
    @staticmethod
    def _credits_remaining(membership):
        if membership["status"] in ("cancelled", "expired", "completed"):
            return 0
        return max(0, membership["credits_total"] -
                   membership["credits_used"])

    def _plan_snapshot(self, membership):
        """Enrollment-time plan terms for a membership.

        Plan edits apply to future enrollments only; a live
        membership keeps the kind/price/credits/freeze allowance/
        restrictions it was sold under. Legacy rows without a
        snapshot fall back to the current plan.
        """
        if membership.get("plan_kind"):
            return {
                "kind": membership["plan_kind"],
                "price_cents": membership["plan_price_cents"],
                "credits_included":
                    membership["plan_credits_included"],
                "max_freeze_days": membership["plan_max_freeze_days"],
                "specialty_restriction":
                    membership["plan_specialty_restriction"],
                "level_restriction":
                    membership["plan_level_restriction"],
            }
        plan = self.get_plan(membership["plan_id"])
        return {k: plan[k] for k in (
            "kind", "price_cents", "credits_included", "max_freeze_days",
            "specialty_restriction", "level_restriction")}

    def _membership_view(self, row):
        view = dict(row)
        view["credits_remaining"] = self._credits_remaining(row)
        plan = self.store.one("SELECT name, kind FROM plans WHERE id = ?",
                              (row["plan_id"],))
        view["plan_name"] = plan["name"] if plan else ""
        view["plan_kind"] = row.get("plan_kind") or \
            (plan["kind"] if plan else "")
        return view

    def get_membership(self, membership_id):
        return self._membership_view(
            self._get("memberships", membership_id, "membership"))

    def _ledger(self, membership, kind, delta, reason="", booking_id=None):
        remaining = self._credits_remaining(membership)
        balance_after = remaining + delta
        if balance_after < 0:
            raise ConflictError(
                "Credit balance would go negative; operation refused.")
        self.store.conn.execute(
            "INSERT INTO credit_ledger(membership_id, member_id, kind, "
            "delta, balance_after, booking_id, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (membership["id"], membership["member_id"], kind, delta,
             balance_after, booking_id, reason,
             self._now().isoformat(timespec="seconds")))
        return balance_after

    @_mutating
    def enroll(self, member_id, plan_id, starts_on=None, notes=""):
        member = self.get_member(member_id)
        plan = self.get_plan(plan_id)
        if member["status"] != "active":
            raise ConflictError(
                f"A {member['status']} member cannot enroll.")
        if not plan["active"]:
            raise ConflictError("That plan is not active.")
        start = self._today(starts_on)
        today = self._today()
        if plan["kind"] == "intro":
            # One intro per member ever, judged on the enrollment-time
            # snapshot so editing a plan's kind cannot erase history.
            prior = self.store.one(
                "SELECT m.id FROM memberships m "
                "LEFT JOIN plans p ON p.id = m.plan_id "
                "WHERE m.member_id = ? AND (m.plan_kind = 'intro' "
                "OR (m.plan_kind = '' AND p.kind = 'intro'))",
                (member_id,))
            if prior:
                raise ConflictError(
                    "Intro offers are one per member; this member "
                    "already used one.")
        expires = start + timedelta(days=plan["validity_days"] - 1)
        # Issued at enrollment (or at the start date for a backdated
        # enrollment), so an advance payment is never "before issue".
        issued = min(today, start)
        due = start.isoformat() if start > today else ""
        invoice_id = self._insert_invoice(
            member_id, "membership",
            f"{plan['name']} ({plan['kind']})", plan["price_cents"],
            issued.isoformat(), due_on=due)
        # A membership whose validity already ended is recorded as
        # expired (historical import), never as live with credits.
        already_expired = expires < today
        status = "expired" if already_expired else "active"
        cur = self.store.conn.execute(
            "INSERT INTO memberships(member_id, plan_id, status, "
            "starts_on, expires_on, credits_total, credits_used, "
            "invoice_id, notes, created_at, plan_kind, "
            "plan_price_cents, plan_credits_included, "
            "plan_max_freeze_days, plan_specialty_restriction, "
            "plan_level_restriction) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (member_id, plan_id, status, start.isoformat(),
             expires.isoformat(), plan["credits_included"], invoice_id,
             d.optional_text(notes, "notes"),
             self._now().isoformat(timespec="seconds"), plan["kind"],
             plan["price_cents"], plan["credits_included"],
             plan["max_freeze_days"], plan["specialty_restriction"],
             plan["level_restriction"]))
        membership_id = cur.lastrowid
        self.store.conn.execute(
            "UPDATE invoices SET membership_id = ? WHERE id = ?",
            (membership_id, invoice_id))
        membership = self._get("memberships", membership_id, "membership")
        if plan["credits_included"]:
            # Ledger balance is computed from the pre-grant balance.
            self._ledger(dict(membership, credits_total=0,
                              status="active"), "grant",
                         plan["credits_included"],
                         reason=f"enrollment in {plan['name']}")
            if already_expired:
                self._ledger(dict(membership, status="active"),
                             "expire", -plan["credits_included"],
                             reason="enrolled after validity ended")
        return self.get_membership(membership_id)

    def list_memberships(self, member_id=None, status=None):
        sql = "SELECT * FROM memberships WHERE 1 = 1"
        params = []
        if member_id is not None:
            sql += " AND member_id = ?"
            params.append(member_id)
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.MEMBERSHIP_STATUSES,
                                           "status"))
        return [self._membership_view(r) for r in self.store.all(
            sql + " ORDER BY expires_on, id", params)]

    def credit_ledger(self, membership_id=None, member_id=None):
        sql = "SELECT * FROM credit_ledger WHERE 1 = 1"
        params = []
        if membership_id is not None:
            sql += " AND membership_id = ?"
            params.append(membership_id)
        if member_id is not None:
            sql += " AND member_id = ?"
            params.append(member_id)
        return self.store.all(sql + " ORDER BY id", params)

    @_mutating
    def adjust_credits(self, membership_id, delta, reason=""):
        membership = self._get("memberships", membership_id, "membership")
        delta = d.require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta must not be zero.")
        if membership["status"] in ("cancelled", "expired", "completed"):
            raise ConflictError(
                f"Cannot adjust credits on a {membership['status']} "
                "membership.")
        if self._plan_snapshot(membership)["kind"] == "unlimited":
            raise ConflictError(
                "Unlimited memberships have no credit balance.")
        new_total = membership["credits_total"] + delta
        if new_total < membership["credits_used"]:
            raise ConflictError(
                "Adjustment would make the credit balance negative.")
        self._ledger(membership, "adjust", delta,
                     reason=d.optional_text(reason, "reason"))
        self.store.conn.execute(
            "UPDATE memberships SET credits_total = ? WHERE id = ?",
            (new_total, membership_id))
        return self.get_membership(membership_id)

    @_mutating
    def freeze_membership(self, membership_id, days, today=None):
        membership = self._get("memberships", membership_id, "membership")
        days = d.require_positive_int(days, "days")
        if membership["status"] != "active":
            raise ConflictError(
                f"Only an active membership can freeze "
                f"(this one is {membership['status']}).")
        allowance = self._plan_snapshot(membership)["max_freeze_days"] \
            - membership["freeze_days_used"]
        if allowance <= 0:
            raise ConflictError(
                "This plan allows no (more) freeze days.")
        if days > allowance:
            raise ConflictError(
                f"Freeze of {days} days exceeds the remaining "
                f"allowance of {allowance} days.")
        start = self._today(today)
        if start > d.parse_date(membership["expires_on"]):
            raise ConflictError("Membership has already expired.")
        ends = start + timedelta(days=days - 1)
        self.store.conn.execute(
            "UPDATE memberships SET status = 'frozen', "
            "freeze_started_on = ?, freeze_ends_on = ? WHERE id = ?",
            (start.isoformat(), ends.isoformat(), membership_id))
        return self.get_membership(membership_id)

    @_mutating
    def unfreeze_membership(self, membership_id, today=None):
        membership = self._get("memberships", membership_id, "membership")
        if membership["status"] != "frozen":
            raise ConflictError("Membership is not frozen.")
        today_date = self._today(today)
        started = d.parse_date(membership["freeze_started_on"])
        if today_date < started:
            raise ValidationError("today is before the freeze started.")
        planned_end = d.parse_date(membership["freeze_ends_on"])
        frozen_days = (min(today_date, planned_end + timedelta(days=1))
                       - started).days
        frozen_days = max(0, frozen_days)
        new_expiry = d.parse_date(membership["expires_on"]) + \
            timedelta(days=frozen_days)
        self.store.conn.execute(
            "UPDATE memberships SET status = 'active', expires_on = ?, "
            "freeze_days_used = freeze_days_used + ?, "
            "freeze_started_on = '', freeze_ends_on = '' WHERE id = ?",
            (new_expiry.isoformat(), frozen_days, membership_id))
        return self.get_membership(membership_id)

    @_mutating
    def cancel_membership(self, membership_id, now=None):
        membership = self._get("memberships", membership_id, "membership")
        if membership["status"] in ("cancelled", "expired", "completed"):
            raise ConflictError(
                f"Membership is already {membership['status']}.")
        now_dt = self._now(now)
        remaining = self._credits_remaining(membership)
        cancelled_bookings, freed_sessions = \
            self._cancel_future_bookings(membership_id, now_dt)
        if remaining:
            self._ledger(membership, "forfeit", -remaining,
                         reason="membership cancelled")
        self.store.conn.execute(
            "UPDATE memberships SET status = 'cancelled', "
            "credits_total = credits_used WHERE id = ?", (membership_id,))
        invoice_result = ""
        if membership["invoice_id"]:
            invoice = self.get_invoice(membership["invoice_id"])
            if invoice["settled_cents"] == 0 and \
                    invoice["status"] in ("open", "paid"):
                self.void_invoice(invoice["id"])
                invoice_result = "voided_unpaid"
            elif invoice["status"] == "open":
                self.write_off_invoice(invoice["id"])
                invoice_result = "written_off_remainder"
            else:
                invoice_result = "paid_refundable"
        # Places freed by the cancellation go to the waitlist now,
        # not whenever someone remembers to run promotion.
        promoted = []
        for session_id in freed_sessions:
            promoted.extend(self._promote_waitlist(session_id, now_dt))
        return {"membership": self.get_membership(membership_id),
                "credits_forfeited": remaining,
                "bookings_cancelled": cancelled_bookings,
                "promoted_booking_ids": promoted,
                "invoice": invoice_result}

    def _cancel_future_bookings(self, membership_id, now_dt,
                                include_past_scheduled=False):
        """Cancel a membership's live bookings; return (count, sessions).

        Settled bookings (attended/no-show/excused) are history and
        are left alone. Waitlist entries tied to the membership are
        expired so they cannot promote on a dead membership.
        """
        sql = ("SELECT b.id, b.session_id FROM bookings b "
               "JOIN class_sessions s ON s.id = b.session_id "
               "WHERE b.membership_id = ? AND b.status = 'booked' "
               "AND s.status = 'scheduled' AND b.settlement IN "
               "('', 'excused', 'excused_credit_refunded')")
        params = [membership_id]
        if not include_past_scheduled:
            sql += " AND s.starts_at > ?"
            params.append(now_dt.isoformat(timespec="seconds"))
        rows = self.store.all(sql, params)
        for row in rows:
            self.store.conn.execute(
                "UPDATE bookings SET status = 'cancelled', "
                "cancelled_at = ?, cancel_reason = 'membership' "
                "WHERE id = ?",
                (now_dt.isoformat(timespec="seconds"), row["id"]))
        self.store.conn.execute(
            "UPDATE waitlist SET status = 'expired' "
            "WHERE membership_id = ? AND status = 'waiting'",
            (membership_id,))
        return len(rows), sorted({r["session_id"] for r in rows})

    @_mutating
    def expire_memberships(self, today=None):
        today_date = self._today(today)
        # A frozen membership is never expired mid-freeze: the freeze
        # exists precisely to protect its credits, and unfreezing
        # extends expiry by the frozen days. Only active rows expire.
        rows = self.store.all(
            "SELECT * FROM memberships WHERE status = 'active' "
            "AND expires_on < ?", (today_date.isoformat(),))
        expired = []
        bookings_cancelled = 0
        promoted = []
        now_dt = datetime.combine(today_date, time.min)
        for membership in rows:
            remaining = self._credits_remaining(membership)
            # Settle the bookings those credits paid for: unsettled
            # bookings on still-scheduled sessions are cancelled so
            # they stop occupying capacity and cannot feed payroll.
            cancelled, freed = self._cancel_future_bookings(
                membership["id"], now_dt, include_past_scheduled=True)
            bookings_cancelled += cancelled
            if remaining:
                self._ledger(membership, "expire", -remaining,
                             reason="membership expired")
            self.store.conn.execute(
                "UPDATE memberships SET status = 'expired', "
                "credits_total = credits_used WHERE id = ?",
                (membership["id"],))
            expired.append(membership["id"])
            for session_id in freed:
                promoted.extend(
                    self._promote_waitlist(session_id, now_dt))
        return {"expired_membership_ids": expired,
                "count": len(expired),
                "bookings_cancelled": bookings_cancelled,
                "promoted_booking_ids": promoted}

    # --------------------------------------------------------- scheduling
    def _check_class_safety(self, class_type, instructor, room, capacity,
                            on_date):
        """Equipment/certification safety rules for a class type."""
        if capacity > room["capacity"]:
            raise ConflictError(
                f"Capacity {capacity} exceeds room capacity "
                f"{room['capacity']}.")
        if class_type == "pilates_reformer":
            if room["reformers"] <= 0:
                raise ConflictError(
                    "Reformer Pilates needs a room with reformers.")
            if capacity > room["reformers"]:
                raise ConflictError(
                    f"Reformer class capacity {capacity} exceeds the "
                    f"{room['reformers']} reformer(s) in the room; "
                    "one student per reformer.")
        if class_type == "aerial":
            if room["aerial_rigs"] <= 0:
                raise ConflictError(
                    "Aerial yoga needs a room with aerial rigs.")
            if capacity > room["aerial_rigs"]:
                raise ConflictError(
                    f"Aerial class capacity {capacity} exceeds the "
                    f"{room['aerial_rigs']} rig(s) in the room; "
                    "one student per rig.")
        if class_type not in ("pilates_reformer", "aerial") and \
                room["mats"] > 0 and capacity > room["mats"]:
            raise ConflictError(
                f"Class capacity {capacity} exceeds the "
                f"{room['mats']} mat(s) in the room.")
        if class_type == "hot_yoga" and not room["heated"]:
            raise ConflictError(
                "Hot yoga requires a heated room.")
        specialty = d.CLASS_TYPE_SPECIALTY[class_type]
        if specialty not in instructor["specialties"]:
            raise ConflictError(
                f"Instructor does not teach {specialty}.")
        if class_type == "prenatal":
            if not self._has_valid_cert(instructor["id"], "prenatal",
                                        on_date):
                raise ConflictError(
                    "Prenatal classes require an instructor with a "
                    "valid (unexpired) prenatal certification.")

    def _check_working_hours(self, starts_at, ends_at):
        settings = self.store.settings()
        if ends_at.date() != starts_at.date():
            raise ValidationError("A class cannot span midnight.")
        if starts_at.time() < d.parse_time(settings["open_time"]) or \
                ends_at.time() > d.parse_time(settings["close_time"]):
            raise ConflictError(
                f"Outside studio hours {settings['open_time']}-"
                f"{settings['close_time']}.")

    def _resource_conflicts(self, instructor_id, room_id, starts_at,
                            ends_at, exclude_session_id=0,
                            exclude_private_id=0, exclude_workshop_id=0):
        start_s = starts_at.isoformat(timespec="seconds")
        end_s = ends_at.isoformat(timespec="seconds")
        sources = (
            ("class_sessions", "class", exclude_session_id),
            ("private_sessions", "private session", exclude_private_id),
            ("workshops", "workshop", exclude_workshop_id),
        )
        for table, label, exclude_id in sources:
            for row in self.store.all(
                    f"SELECT id, instructor_id, room_id FROM {table} "
                    "WHERE status = 'scheduled' AND id != ? "
                    "AND starts_at < ? AND ? < ends_at",
                    (exclude_id, end_s, start_s)):
                if row["instructor_id"] == instructor_id:
                    raise ConflictError(
                        f"Instructor is already booked for {label} "
                        f"{row['id']} at that time.")
                if row["room_id"] == room_id:
                    raise ConflictError(
                        f"Room is already booked for {label} "
                        f"{row['id']} at that time.")

    def _validate_slot_fields(self, weekday, start_time, duration,
                              instructor_id, room_id, class_type,
                              capacity):
        if isinstance(weekday, str):
            name = weekday.strip().lower()
            if name not in d.WEEKDAY_NAMES:
                raise ValidationError(f"Unknown weekday {weekday!r}.")
            weekday = d.WEEKDAY_NAMES.index(name)
        d.require_int(weekday, "weekday")
        if not 0 <= weekday <= 6:
            raise ValidationError("weekday must be 0 (Mon) .. 6 (Sun).")
        start = d.parse_time(start_time, "start_time")
        duration = d.require_positive_int(duration, "duration_minutes")
        if duration > 12 * 60:
            raise ValidationError("A class cannot exceed 12 hours.")
        class_type = d.require_choice(class_type, d.CLASS_TYPES,
                                      "class_type")
        capacity = d.require_positive_int(capacity, "capacity")
        instructor = self.get_instructor(instructor_id)
        room = self.get_room(room_id)
        if not instructor["active"]:
            raise ConflictError("Instructor is not active.")
        if not room["active"]:
            raise ConflictError("Room is not active.")
        # Safety checked against a representative future date so a
        # prenatal cert that is already expired is caught at slot
        # creation; generation re-checks per occurrence date.
        self._check_class_safety(class_type, instructor, room, capacity,
                                 self._today())
        # Studio hours and instructor availability are validated at
        # slot creation, not discovered as skipped generations later.
        representative = datetime.combine(
            date(2000, 1, 3) + timedelta(days=weekday), start)
        self._check_working_hours(
            representative, representative + timedelta(minutes=duration))
        self._check_availability(
            instructor_id, representative,
            representative + timedelta(minutes=duration))
        return weekday, start, duration, class_type, capacity

    @_mutating
    def add_timetable_slot(self, weekday, start_time, instructor_id,
                           room_id, class_type, duration_minutes=60,
                           title="", level="all_levels", capacity=None,
                           effective_from="", effective_to=""):
        room = self.get_room(room_id)
        if capacity is None:
            capacity = room["capacity"]
        weekday, start, duration, class_type, capacity = \
            self._validate_slot_fields(weekday, start_time,
                                       duration_minutes, instructor_id,
                                       room_id, class_type, capacity)
        level = d.require_choice(level, d.LEVELS, "level")
        eff_from = d.optional_date(effective_from, "effective_from")
        eff_to = d.optional_date(effective_to, "effective_to")
        if eff_from and eff_to and eff_to < eff_from:
            raise ValidationError(
                "effective_to is before effective_from.")
        # A slot must not collide with another active slot.
        new_start = datetime.combine(date(2000, 1, 3) +
                                     timedelta(days=weekday),
                                     start)
        new_end = new_start + timedelta(minutes=duration)
        for slot in self.store.all(
                "SELECT * FROM timetable_slots WHERE active = 1 "
                "AND weekday = ?", (weekday,)):
            other_start = datetime.combine(
                new_start.date(), d.parse_time(slot["start_time"]))
            other_end = other_start + timedelta(
                minutes=slot["duration_minutes"])
            # Seasonal successors with disjoint effective ranges are
            # not conflicts; only overlapping ranges collide.
            ranges_overlap = not (
                (eff_to and slot["effective_from"] and
                 eff_to < slot["effective_from"]) or
                (slot["effective_to"] and eff_from and
                 slot["effective_to"] < eff_from))
            if ranges_overlap and d.overlaps(
                    new_start, new_end, other_start, other_end):
                if slot["instructor_id"] == instructor_id:
                    raise ConflictError(
                        f"Instructor already has slot {slot['id']} "
                        "overlapping that weekly time.")
                if slot["room_id"] == room_id:
                    raise ConflictError(
                        f"Room already has slot {slot['id']} "
                        "overlapping that weekly time.")
        cur = self.store.conn.execute(
            "INSERT INTO timetable_slots(weekday, start_time, "
            "duration_minutes, instructor_id, room_id, class_type, "
            "title, level, capacity, effective_from, effective_to) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (weekday, d.format_time(start), duration, instructor_id,
             room_id, class_type, d.optional_text(title, "title", 200),
             level, capacity, eff_from, eff_to))
        return self.store.one(
            "SELECT * FROM timetable_slots WHERE id = ?",
            (cur.lastrowid,))

    def list_timetable_slots(self, active_only=False):
        sql = "SELECT * FROM timetable_slots"
        if active_only:
            sql += " WHERE active = 1"
        return self.store.all(sql + " ORDER BY weekday, start_time, id")

    @_mutating
    def set_slot_active(self, slot_id, active):
        self._get("timetable_slots", slot_id, "timetable slot")
        self.store.conn.execute(
            "UPDATE timetable_slots SET active = ? WHERE id = ?",
            (int(d.require_bool(active, "active")), slot_id))
        return self.store.one(
            "SELECT * FROM timetable_slots WHERE id = ?", (slot_id,))

    @_mutating
    def generate_sessions(self, date_from, date_to, now=None):
        """Materialize weekly slots into dated sessions, idempotently.

        Existing occurrences (including cancelled ones) are never
        duplicated or silently rebooked; conflicting occurrences are
        skipped and reported.
        """
        start_date = d.parse_date(date_from, "date_from")
        end_date = d.parse_date(date_to, "date_to")
        if end_date < start_date:
            raise ValidationError("date_to is before date_from.")
        if (end_date - start_date).days > 366:
            raise ValidationError(
                "Generate at most one year of sessions at a time.")
        created, skipped = [], []
        for slot in self.list_timetable_slots(active_only=True):
            day = start_date + timedelta(
                days=(slot["weekday"] - start_date.weekday()) % 7)
            while day <= end_date:
                if slot["effective_from"] and \
                        day < d.parse_date(slot["effective_from"]):
                    day += timedelta(days=7)
                    continue
                if slot["effective_to"] and \
                        day > d.parse_date(slot["effective_to"]):
                    break
                starts_at = datetime.combine(
                    day, d.parse_time(slot["start_time"]))
                ends_at = starts_at + timedelta(
                    minutes=slot["duration_minutes"])
                existing = self.store.one(
                    "SELECT id FROM class_sessions WHERE slot_id = ? "
                    "AND starts_at = ?",
                    (slot["id"], starts_at.isoformat(timespec="seconds")))
                if existing:
                    skipped.append({"slot_id": slot["id"],
                                    "starts_at": starts_at.isoformat(),
                                    "reason": "already exists"})
                else:
                    try:
                        session = self._insert_session(
                            slot["instructor_id"], slot["room_id"],
                            slot["class_type"], starts_at, ends_at,
                            slot["capacity"], slot["title"],
                            slot["level"], slot_id=slot["id"],
                            backfill=starts_at < self._now(now))
                        created.append(session["id"])
                    except (ConflictError, ValidationError) as exc:
                        skipped.append({"slot_id": slot["id"],
                                        "starts_at":
                                            starts_at.isoformat(),
                                        "reason": str(exc)})
                day += timedelta(days=7)
        return {"created_session_ids": created,
                "created_count": len(created), "skipped": skipped}

    def _insert_session(self, instructor_id, room_id, class_type,
                        starts_at, ends_at, capacity, title, level,
                        slot_id=None, notes="", backfill=False):
        instructor = self.get_instructor(instructor_id)
        room = self.get_room(room_id)
        if not instructor["active"]:
            raise ConflictError("Instructor is not active.")
        if not room["active"]:
            raise ConflictError("Room is not active.")
        self._check_working_hours(starts_at, ends_at)
        self._check_class_safety(class_type, instructor, room, capacity,
                                 starts_at.date())
        self._check_availability(instructor_id, starts_at, ends_at)
        self._resource_conflicts(instructor_id, room_id, starts_at,
                                 ends_at)
        cur = self.store.conn.execute(
            "INSERT INTO class_sessions(slot_id, instructor_id, "
            "room_id, class_type, title, level, starts_at, ends_at, "
            "capacity, status, notes, created_at, backfill) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?)",
            (slot_id, instructor_id, room_id, class_type, title, level,
             starts_at.isoformat(timespec="seconds"),
             ends_at.isoformat(timespec="seconds"), capacity, notes,
             self._now().isoformat(timespec="seconds"),
             int(bool(backfill))))
        return self.get_session(cur.lastrowid)

    @_mutating
    def create_session(self, instructor_id, room_id, class_type,
                       starts_at, duration_minutes=60, title="",
                       level="all_levels", capacity=None, notes="",
                       now=None, backfill=False):
        starts = d.parse_datetime(starts_at, "starts_at")
        now_dt = self._now(now)
        if starts < now_dt and not backfill:
            if starts.date() < now_dt.date():
                raise ConflictError(
                    "Sessions cannot be created in the past (pass "
                    "backfill=True for historical records; backfilled "
                    "sessions are flagged and excluded from payroll).")
            # Earlier today: a same-day record, flagged as backfill
            # so it can never feed payroll.
            backfill = True
        duration = d.require_positive_int(duration_minutes,
                                          "duration_minutes")
        if duration > 12 * 60:
            raise ValidationError("A class cannot exceed 12 hours.")
        class_type = d.require_choice(class_type, d.CLASS_TYPES,
                                      "class_type")
        level = d.require_choice(level, d.LEVELS, "level")
        room = self.get_room(room_id)
        if capacity is None:
            capacity = room["capacity"]
        capacity = d.require_positive_int(capacity, "capacity")
        return self._insert_session(
            instructor_id, room_id, class_type, starts,
            starts + timedelta(minutes=duration), capacity,
            d.optional_text(title, "title", 200), level,
            notes=d.optional_text(notes, "notes"), backfill=backfill)

    def get_session(self, session_id):
        row = self._get("class_sessions", session_id, "class session")
        # An excused booking has released its place (credit refunded,
        # waitlist may promote into it), so it does not occupy one.
        row["booked_count"] = self.store.scalar(
            "SELECT COUNT(*) FROM bookings WHERE session_id = ? "
            "AND status = 'booked' AND attendance != 'excused'",
            (session_id,))
        row["waitlist_count"] = self.store.scalar(
            "SELECT COUNT(*) FROM waitlist WHERE session_id = ? "
            "AND status = 'waiting'", (session_id,))
        row["places_left"] = max(0, row["capacity"] - row["booked_count"])
        return row

    def list_sessions(self, date_from=None, date_to=None,
                      class_type=None, instructor_id=None,
                      room_id=None, status=None):
        sql = "SELECT id FROM class_sessions WHERE 1 = 1"
        params = []
        if date_from:
            sql += " AND starts_at >= ?"
            params.append(d.parse_date(date_from, "date_from")
                          .isoformat())
        if date_to:
            sql += " AND starts_at < ?"
            params.append((d.parse_date(date_to, "date_to") +
                           timedelta(days=1)).isoformat())
        if class_type:
            sql += " AND class_type = ?"
            params.append(d.require_choice(class_type, d.CLASS_TYPES,
                                           "class_type"))
        if instructor_id is not None:
            sql += " AND instructor_id = ?"
            params.append(instructor_id)
        if room_id is not None:
            sql += " AND room_id = ?"
            params.append(room_id)
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.SESSION_STATUSES,
                                           "status"))
        return [self.get_session(r["id"]) for r in self.store.all(
            sql + " ORDER BY starts_at, id", params)]

    @_mutating
    def update_session_capacity(self, session_id, capacity, now=None):
        session = self.get_session(session_id)
        capacity = d.require_positive_int(capacity, "capacity")
        if session["status"] != "scheduled":
            raise ConflictError("Only a scheduled class can change.")
        if capacity < session["booked_count"]:
            raise ConflictError(
                "Capacity cannot drop below current bookings.")
        room = self.get_room(session["room_id"])
        instructor = self.get_instructor(session["instructor_id"])
        self._check_class_safety(
            session["class_type"], instructor, room, capacity,
            d.parse_datetime(session["starts_at"]).date())
        self.store.conn.execute(
            "UPDATE class_sessions SET capacity = ? WHERE id = ?",
            (capacity, session_id))
        promoted = self._promote_waitlist(session_id, now)
        result = self.get_session(session_id)
        result["promoted_booking_ids"] = promoted
        return result

    def _snapshot_pay(self, table, row_id, instructor_id):
        """Freeze instructor pay terms onto a completed item so a
        later pay change cannot rewrite a closed payroll period."""
        instructor = self._get("instructors", instructor_id,
                               "instructor")
        self.store.conn.execute(
            f"UPDATE {table} SET pay_per_class_snapshot_cents = ?, "
            "pay_percent_snapshot_bps = ? WHERE id = ?",
            (instructor["pay_per_class_cents"],
             instructor["pay_percent_bps"], row_id))

    @_mutating
    def complete_session(self, session_id, now=None):
        session = self.get_session(session_id)
        if session["status"] != "scheduled":
            raise ConflictError(
                f"A {session['status']} class cannot be completed.")
        if self._now(now) < d.parse_datetime(session["ends_at"]):
            raise ConflictError(
                "A class cannot be completed before it ends, so "
                "payroll only counts taught classes.")
        self.store.conn.execute(
            "UPDATE class_sessions SET status = 'completed' "
            "WHERE id = ?", (session_id,))
        self._snapshot_pay("class_sessions", session_id,
                           session["instructor_id"])
        return self.get_session(session_id)

    @_mutating
    def cancel_session(self, session_id, now=None, reason="studio"):
        session = self.get_session(session_id)
        if session["status"] == "completed":
            raise ConflictError("A completed class cannot be cancelled.")
        if session["status"] == "cancelled":
            return {"session": session, "bookings_cancelled": 0,
                    "credits_refunded": 0}
        now_dt = self._now(now)
        refunded = 0
        bookings = self.store.all(
            "SELECT * FROM bookings WHERE session_id = ? "
            "AND status = 'booked'", (session_id,))
        for booking in bookings:
            # Exactly one settlement per booking: a booking already
            # settled (excused refund, no-show forfeit, attended)
            # must not be refunded again by the studio cancel, and
            # its settlement/fee history is preserved.
            already_settled = bool(booking["settlement"])
            if not already_settled and \
                    self._refund_booking_credit(
                        booking, "studio cancelled class"):
                refunded += 1
            if already_settled:
                self.store.conn.execute(
                    "UPDATE bookings SET status = 'cancelled', "
                    "cancelled_at = ?, cancel_reason = ? WHERE id = ?",
                    (now_dt.isoformat(timespec="seconds"),
                     d.optional_text(reason, "reason", 200),
                     booking["id"]))
            else:
                self.store.conn.execute(
                    "UPDATE bookings SET status = 'cancelled', "
                    "settlement = 'studio_cancelled', "
                    "cancelled_at = ?, cancel_reason = ? WHERE id = ?",
                    (now_dt.isoformat(timespec="seconds"),
                     d.optional_text(reason, "reason", 200),
                     booking["id"]))
        self.store.conn.execute(
            "UPDATE waitlist SET status = 'expired' "
            "WHERE session_id = ? AND status = 'waiting'", (session_id,))
        self.store.conn.execute(
            "UPDATE class_sessions SET status = 'cancelled' "
            "WHERE id = ?", (session_id,))
        return {"session": self.get_session(session_id),
                "bookings_cancelled": len(bookings),
                "credits_refunded": refunded}

    # ----------------------------------------------------------- bookings
    def get_booking(self, booking_id):
        return self._get("bookings", booking_id, "booking")

    def list_bookings(self, session_id=None, member_id=None, status=None):
        sql = "SELECT * FROM bookings WHERE 1 = 1"
        params = []
        if session_id is not None:
            sql += " AND session_id = ?"
            params.append(session_id)
        if member_id is not None:
            sql += " AND member_id = ?"
            params.append(member_id)
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.BOOKING_STATUSES,
                                           "status"))
        return self.store.all(sql + " ORDER BY id", params)

    # Audience rules by class type: (min_age, max_age) on class date.
    _AGE_RULES = {"kids": (0, 17), "seniors": (55, 130),
                  "hot_yoga": (16, 130), "prenatal": (18, 130)}

    def _check_age(self, member, class_type, on_date):
        rule = self._AGE_RULES.get(class_type)
        if not rule:
            return
        if not member["birthdate"]:
            raise ConflictError(
                f"A birthdate is required to book {class_type} "
                "(age-gated class type).")
        age = d.age_on(member["birthdate"], on_date)
        low, high = rule
        if not low <= age <= high:
            raise ConflictError(
                f"{class_type} is for ages {low}-{high}; member is "
                f"{age} on the class date.")

    def _check_member_can_book(self, member, session):
        if member["status"] != "active":
            raise ConflictError(
                f"A {member['status']} member cannot book classes.")
        if not d.level_allows(member["level"], session["level"]):
            raise ConflictError(
                f"This class is pitched at {session['level']} level; "
                f"member level is {member['level']}.")
        starts = d.parse_datetime(session["starts_at"])
        self._check_age(member, session["class_type"], starts.date())
        if self._setting_int("waiver_required") and \
                not self.waiver_valid_on(member, starts.date()):
            raise ConflictError(
                "No signed, in-date waiver on file for the class date.")
        overlap = self.store.one(
            "SELECT b.id FROM bookings b JOIN class_sessions s "
            "ON s.id = b.session_id WHERE b.member_id = ? "
            "AND b.status = 'booked' AND b.attendance != 'excused' "
            "AND s.status = 'scheduled' "
            "AND s.starts_at < ? AND ? < s.ends_at",
            (member["id"], session["ends_at"], session["starts_at"]))
        if overlap:
            raise ConflictError(
                f"Member already has an overlapping booking "
                f"({overlap['id']}).")
        private_overlap = self.store.one(
            "SELECT id FROM private_sessions WHERE member_id = ? "
            "AND status = 'scheduled' AND starts_at < ? "
            "AND ? < ends_at",
            (member["id"], session["ends_at"], session["starts_at"]))
        if private_overlap:
            raise ConflictError(
                "Member has an overlapping private session.")
        self._check_member_workshop_overlap(
            member["id"], session["starts_at"], session["ends_at"])

    def _check_member_workshop_overlap(self, member_id, starts_at,
                                       ends_at, exclude_workshop_id=0):
        row = self.store.one(
            "SELECT t.id FROM workshop_tickets t "
            "JOIN workshops w ON w.id = t.workshop_id "
            "WHERE t.member_id = ? AND t.status = 'sold' "
            "AND w.status = 'scheduled' AND w.id != ? "
            "AND w.starts_at < ? AND ? < w.ends_at",
            (member_id, exclude_workshop_id, ends_at, starts_at))
        if row:
            raise ConflictError(
                "Member has an overlapping workshop ticket.")

    def _check_session_still_valid(self, session):
        instructor = self.get_instructor(session["instructor_id"])
        room = self.get_room(session["room_id"])
        if not instructor["active"]:
            raise ConflictError(
                "The instructor for this class is no longer active.")
        if not room["active"]:
            raise ConflictError(
                "The room for this class is no longer active.")
        self._check_class_safety(
            session["class_type"], instructor, room, session["capacity"],
            d.parse_datetime(session["starts_at"]).date())

    def _membership_usable(self, membership, session):
        """Return (usable, reason, value_cents, consumes_credit)."""
        plan = self._plan_snapshot(membership)
        starts = d.parse_datetime(session["starts_at"]).date()
        if membership["status"] == "frozen":
            return False, "membership is frozen", 0, False
        if membership["status"] != "active":
            return False, f"membership is {membership['status']}", 0, False
        if starts < d.parse_date(membership["starts_on"]):
            return False, "membership has not started yet", 0, False
        if starts > d.parse_date(membership["expires_on"]):
            return False, "membership expires before the class", 0, False
        specialty = d.CLASS_TYPE_SPECIALTY[session["class_type"]]
        if plan["specialty_restriction"] and \
                plan["specialty_restriction"] not in (
                    specialty, session["class_type"]):
            return False, ("plan is restricted to "
                           f"{plan['specialty_restriction']}"), 0, False
        if plan["level_restriction"] and \
                session["level"] not in ("all_levels",
                                         plan["level_restriction"]):
            return False, ("plan is restricted to "
                           f"{plan['level_restriction']} classes"), 0, False
        if plan["kind"] == "unlimited":
            return True, "", self._setting_int(
                "unlimited_visit_value_cents"), False
        if self._credits_remaining(membership) <= 0:
            return False, "no credits remaining", 0, False
        # Value from the enrollment-time snapshot, cumulative-rounded
        # so a pack's credits sum to exactly its price; goodwill
        # adjustments to credits_total do not dilute the value.
        pack_size = plan["credits_included"] or \
            max(1, membership["credits_total"])
        value = d.credit_value_cents(
            plan["price_cents"], pack_size, membership["credits_used"])
        return True, "", value, True

    def _resolve_membership(self, member_id, session, membership_id=None):
        if membership_id is not None:
            membership = self._get("memberships", membership_id,
                                   "membership")
            if membership["member_id"] != member_id:
                raise ConflictError(
                    "That membership belongs to another member.")
            usable, reason, value, consumes = self._membership_usable(
                membership, session)
            if not usable:
                raise ConflictError(f"Cannot book: {reason}.")
            return membership, value, consumes
        candidates = []
        for membership in self.store.all(
                "SELECT * FROM memberships WHERE member_id = ? "
                "ORDER BY expires_on, id", (member_id,)):
            usable, _reason, value, consumes = self._membership_usable(
                membership, session)
            if usable:
                # Spend expiring credits before unlimited visits.
                candidates.append((0 if consumes else 1,
                                   membership["expires_on"],
                                   membership["id"], membership, value,
                                   consumes))
        if not candidates:
            raise ConflictError(
                "Member has no usable membership/credits for this "
                "class (check expiry, freeze, restrictions, balance).")
        candidates.sort(key=lambda c: c[:3])
        _p, _e, _i, membership, value, consumes = candidates[0]
        return membership, value, consumes

    def _insert_booking(self, session, member, membership, value,
                        consumes, now_dt):
        cur = self.store.conn.execute(
            "INSERT INTO bookings(session_id, member_id, "
            "membership_id, credit_consumed, value_cents, status, "
            "booked_at) VALUES (?, ?, ?, ?, ?, 'booked', ?)",
            (session["id"], member["id"], membership["id"],
             int(consumes), value, now_dt.isoformat(timespec="seconds")))
        booking_id = cur.lastrowid
        if consumes:
            self._ledger(membership, "consume", -1,
                         reason=f"booking {booking_id}",
                         booking_id=booking_id)
            self.store.conn.execute(
                "UPDATE memberships SET credits_used = credits_used + 1 "
                "WHERE id = ?", (membership["id"],))
        return self.get_booking(booking_id)

    @_mutating
    def book(self, session_id, member_id, membership_id=None, now=None):
        session = self.get_session(session_id)
        member = self.get_member(member_id)
        now_dt = self._now(now)
        starts = d.parse_datetime(session["starts_at"])
        if session["status"] != "scheduled":
            raise ConflictError(
                f"A {session['status']} class cannot be booked.")
        if starts <= now_dt:
            raise ConflictError(
                "That class has already started; past classes cannot "
                "be booked.")
        window = self._setting_int("booking_window_days")
        if starts > now_dt + timedelta(days=window):
            raise ConflictError(
                f"Bookings open {window} day(s) ahead; this class is "
                "outside the booking window.")
        self._check_session_still_valid(session)
        if session["booked_count"] >= session["capacity"]:
            raise ConflictError(
                "Class is full; join the waitlist instead.")
        self._check_member_can_book(member, session)
        membership, value, consumes = self._resolve_membership(
            member_id, session, membership_id)
        return self._insert_booking(session, member, membership, value,
                                    consumes, now_dt)

    def _refund_booking_credit(self, booking, reason):
        """Return a consumed credit if the membership can still hold
        it. Returns True when refunded."""
        if not booking["credit_consumed"] or not booking["membership_id"]:
            return False
        membership = self._get("memberships", booking["membership_id"],
                               "membership")
        if membership["status"] not in ("active", "frozen"):
            return False
        if membership["credits_used"] <= 0:
            # Nothing to give back; refunding would mint a credit
            # beyond the pack size (credits_used going negative).
            return False
        if self._credits_remaining(membership) >= \
                membership["credits_total"]:
            return False
        self._ledger(membership, "refund", 1, reason=reason,
                     booking_id=booking["id"])
        self.store.conn.execute(
            "UPDATE memberships SET credits_used = credits_used - 1 "
            "WHERE id = ?", (membership["id"],))
        return True

    def _charge_fee(self, member_id, amount_cents, description, on_date):
        if amount_cents <= 0:
            return None
        return self._insert_invoice(member_id, "fee", description,
                                    amount_cents, on_date.isoformat())

    @_mutating
    def cancel_booking(self, booking_id, now=None, reason="member"):
        booking = self.get_booking(booking_id)
        if booking["status"] == "cancelled":
            return {"booking": booking, "outcome": "already_cancelled",
                    "credit_refunded": False, "fee_invoice_id": None,
                    "promoted_booking_ids": []}
        session = self.get_session(booking["session_id"])
        if session["status"] != "scheduled":
            raise ConflictError(
                "Bookings of a completed/cancelled class cannot be "
                "cancelled.")
        if booking["settlement"]:
            raise ConflictError(
                "This booking is already settled "
                f"({booking['settlement']}); it cannot also be "
                "cancelled into a credit refund.")
        now_dt = self._now(now)
        starts = d.parse_datetime(session["starts_at"])
        if now_dt >= starts:
            raise ConflictError(
                "That class has already started; settle it through "
                "attendance (present/absent/excused/no-show), not "
                "cancellation.")
        outcome = d.cancellation_outcome(
            starts, now_dt, self._setting_int("free_cancel_hours"))
        credit_refunded = False
        fee_invoice_id = None
        if outcome == "free":
            credit_refunded = self._refund_booking_credit(
                booking, "timely cancellation")
            settlement = "cancelled_free"
        else:
            settlement = "cancelled_late"
            fee_invoice_id = self._charge_fee(
                booking["member_id"],
                self._setting_int("late_cancel_fee_cents"),
                f"Late cancellation fee for class {session['id']} "
                f"({session['class_type']})", now_dt.date())
        self.store.conn.execute(
            "UPDATE bookings SET status = 'cancelled', settlement = ?, "
            "fee_invoice_id = ?, cancelled_at = ?, cancel_reason = ? "
            "WHERE id = ?",
            (settlement, fee_invoice_id,
             now_dt.isoformat(timespec="seconds"),
             d.optional_text(reason, "reason", 200), booking_id))
        promoted = self._promote_waitlist(session["id"], now_dt)
        return {"booking": self.get_booking(booking_id),
                "outcome": outcome, "credit_refunded": credit_refunded,
                "fee_invoice_id": fee_invoice_id,
                "promoted_booking_ids": promoted}

    @_mutating
    def mark_attendance(self, booking_id, attendance, now=None):
        booking = self.get_booking(booking_id)
        attendance = d.require_choice(attendance, d.ATTENDANCE_STATUSES,
                                      "attendance")
        if attendance == "pending":
            raise ValidationError(
                "Use present/late/absent/no_show/excused.")
        if booking["status"] != "booked":
            raise ConflictError(
                "Attendance needs an active booking.")
        session = self.get_session(booking["session_id"])
        if session["status"] == "cancelled":
            raise ConflictError("That class was cancelled.")
        now_dt = self._now(now)
        starts = d.parse_datetime(session["starts_at"])
        if attendance in ("present", "late") and \
                now_dt < starts - timedelta(hours=2):
            raise ConflictError(
                "Check-in opens 2 hours before the class starts.")
        if attendance in ("absent", "no_show") and now_dt < starts:
            raise ConflictError(
                "Absence/no-show cannot be marked before the class "
                "starts.")
        previous = booking["attendance"]
        if previous == attendance:
            return booking  # idempotent
        # A paid/part-paid no-show fee can never be silently orphaned
        # by correcting attendance, nor charged a second time by
        # flipping back: refuse the correction while money is held.
        fee = self.get_invoice(booking["fee_invoice_id"]) \
            if booking["fee_invoice_id"] else None
        if previous in ("absent", "no_show") and \
                attendance not in ("absent", "no_show") and fee and \
                fee["settled_cents"] > 0:
            raise ConflictError(
                "The no-show fee for this booking was already paid "
                f"({fee['settled_cents']} settled on invoice "
                f"{fee['id']}); attendance cannot be corrected away "
                "from no-show until that fee is refunded.")
        # Reversing an excused absence re-takes a place: it must
        # still be free and must not overlap the member's other
        # commitments (the place may have gone to the waitlist).
        if previous == "excused" and attendance != "excused":
            if session["booked_count"] >= session["capacity"]:
                raise ConflictError(
                    "The excused place was already given to another "
                    "member; attendance cannot be changed away from "
                    "excused.")
            member = self.get_member(booking["member_id"])
            overlap = self.store.one(
                "SELECT b.id FROM bookings b JOIN class_sessions s "
                "ON s.id = b.session_id WHERE b.member_id = ? "
                "AND b.id != ? AND b.status = 'booked' "
                "AND b.attendance != 'excused' "
                "AND s.status = 'scheduled' AND s.starts_at < ? "
                "AND ? < s.ends_at",
                (member["id"], booking_id, session["ends_at"],
                 session["starts_at"]))
            if overlap:
                raise ConflictError(
                    "Member has an overlapping booking; attendance "
                    "cannot be changed away from excused.")
        # Reverse the previous settlement's side effects.
        if previous == "excused" and booking["settlement"] == \
                "excused_credit_refunded":
            membership = self._get("memberships",
                                   booking["membership_id"], "membership")
            if self._credits_remaining(membership) <= 0:
                raise ConflictError(
                    "The refunded credit was already spent; attendance "
                    "cannot be changed away from excused.")
            self._ledger(membership, "consume", -1,
                         reason="excused absence reversed",
                         booking_id=booking_id)
            self.store.conn.execute(
                "UPDATE memberships SET credits_used = credits_used + 1 "
                "WHERE id = ?", (membership["id"],))
        settlement = ""
        fee_invoice_id = None
        if attendance in ("present", "late"):
            settlement = "attended"
        elif attendance == "excused":
            refunded = self._refund_booking_credit(
                booking, "excused absence")
            settlement = "excused_credit_refunded" if refunded \
                else "excused"
        elif attendance in ("absent", "no_show"):
            settlement = "no_show"
            if previous in ("absent", "no_show") and fee:
                # Same absence, renamed: keep the one fee invoice.
                fee_invoice_id = fee["id"]
            else:
                fee_invoice_id = self._charge_fee(
                    booking["member_id"],
                    self._setting_int("no_show_fee_cents"),
                    f"No-show fee for class {session['id']} "
                    f"({session['class_type']})", now_dt.date())
        if previous in ("absent", "no_show") and \
                attendance not in ("absent", "no_show") and fee:
            if fee["status"] == "open" and fee["settled_cents"] == 0:
                self.void_invoice(fee["id"])
            elif fee["status"] == "written_off":
                # Keep the link so flipping back cannot re-charge.
                fee_invoice_id = fee["id"]
        self.store.conn.execute(
            "UPDATE bookings SET attendance = ?, settlement = ?, "
            "fee_invoice_id = ? WHERE id = ?",
            (attendance, settlement, fee_invoice_id, booking_id))
        if attendance == "excused" and now_dt < starts:
            # Pre-class excused frees the place immediately.
            self._promote_waitlist(session["id"], now_dt)
        return self.get_booking(booking_id)

    def class_roster(self, session_id):
        session = self.get_session(session_id)
        rows = self.store.all(
            "SELECT b.*, m.name AS member_name, m.level AS member_level,"
            " m.health_flag, m.health_notes FROM bookings b "
            "JOIN members m ON m.id = b.member_id "
            "WHERE b.session_id = ? AND b.status = 'booked' "
            "ORDER BY m.name, b.id", (session_id,))
        return {"session": session, "roster": rows,
                "waitlist": self.list_waitlist(session_id=session_id,
                                               status="waiting")}

    # ----------------------------------------------------------- waitlist
    @_mutating
    def join_waitlist(self, session_id, member_id, membership_id=None,
                      now=None):
        session = self.get_session(session_id)
        member = self.get_member(member_id)
        now_dt = self._now(now)
        starts = d.parse_datetime(session["starts_at"])
        if session["status"] != "scheduled":
            raise ConflictError(
                f"A {session['status']} class has no waitlist.")
        if starts <= now_dt:
            raise ConflictError("That class has already started.")
        window = self._setting_int("booking_window_days")
        if starts > now_dt + timedelta(days=window):
            raise ConflictError(
                "That class is outside the booking window.")
        self._check_session_still_valid(session)
        if self.store.one(
                "SELECT id FROM waitlist WHERE session_id = ? "
                "AND member_id = ? AND status = 'waiting'",
                (session_id, member_id)):
            raise ConflictError(
                "Member is already on the waitlist for this class.")
        self._check_member_can_book(member, session)
        # Validate a usable membership exists now, without consuming.
        self._resolve_membership(member_id, session, membership_id)
        cur = self.store.conn.execute(
            "INSERT INTO waitlist(session_id, member_id, membership_id,"
            " status, created_at, expires_at) "
            "VALUES (?, ?, ?, 'waiting', ?, ?)",
            (session_id, member_id, membership_id,
             now_dt.isoformat(timespec="seconds"),
             session["starts_at"]))
        waitlist_id = cur.lastrowid
        self._promote_waitlist(session_id, now_dt)
        return self.store.one("SELECT * FROM waitlist WHERE id = ?",
                              (waitlist_id,))

    def list_waitlist(self, session_id=None, status=None):
        sql = "SELECT * FROM waitlist WHERE 1 = 1"
        params = []
        if session_id is not None:
            sql += " AND session_id = ?"
            params.append(session_id)
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.WAITLIST_STATUSES,
                                           "status"))
        return self.store.all(sql + " ORDER BY id", params)

    @_mutating
    def cancel_waitlist(self, waitlist_id):
        entry = self._get("waitlist", waitlist_id, "waitlist entry")
        if entry["status"] != "waiting":
            raise ConflictError(
                f"A {entry['status']} waitlist entry cannot cancel.")
        self.store.conn.execute(
            "UPDATE waitlist SET status = 'cancelled' WHERE id = ?",
            (waitlist_id,))
        return self.store.one("SELECT * FROM waitlist WHERE id = ?",
                              (waitlist_id,))

    def _promote_waitlist(self, session_id, now=None):
        """Promote waiting members into free places, in queue order.

        Members who are no longer eligible (waiver, credits, overlap,
        frozen) are skipped and stay waiting until the class starts.
        """
        now_dt = self._now(now)
        promoted = []
        while True:
            session = self.get_session(session_id)
            if session["status"] != "scheduled":
                break
            if d.parse_datetime(session["starts_at"]) <= now_dt:
                self.store.conn.execute(
                    "UPDATE waitlist SET status = 'expired' "
                    "WHERE session_id = ? AND status = 'waiting'",
                    (session_id,))
                break
            if session["booked_count"] >= session["capacity"]:
                break
            entries = self.list_waitlist(session_id=session_id,
                                         status="waiting")
            progressed = False
            for entry in entries:
                try:
                    member = self.get_member(entry["member_id"])
                    self._check_session_still_valid(session)
                    self._check_member_can_book(member, session)
                    membership, value, consumes = \
                        self._resolve_membership(
                            entry["member_id"], session,
                            entry["membership_id"])
                except (ConflictError, ValidationError):
                    continue
                booking = self._insert_booking(
                    session, member, membership, value, consumes, now_dt)
                self.store.conn.execute(
                    "UPDATE waitlist SET status = 'promoted', "
                    "promoted_booking_id = ? WHERE id = ?",
                    (booking["id"], entry["id"]))
                promoted.append(booking["id"])
                progressed = True
                break
            if not progressed:
                break
        return promoted

    @_mutating
    def promote_waitlist(self, session_id, now=None):
        self.get_session(session_id)
        return {"promoted_booking_ids":
                self._promote_waitlist(session_id, now)}

    # ---------------------------------------------- private & workshops
    @_mutating
    def book_private_session(self, member_id, instructor_id, room_id,
                             starts_at, duration_minutes=60, focus="",
                             participants=1, price_cents=0, notes="",
                             now=None):
        member = self.get_member(member_id)
        if member["status"] != "active":
            raise ConflictError("A non-active member cannot book.")
        instructor = self.get_instructor(instructor_id)
        room = self.get_room(room_id)
        if not instructor["active"] or not room["active"]:
            raise ConflictError("Instructor/room is not active.")
        starts = d.parse_datetime(starts_at, "starts_at")
        if starts <= self._now(now):
            raise ConflictError(
                "Private sessions cannot be booked in the past.")
        duration = d.require_positive_int(duration_minutes,
                                          "duration_minutes")
        if duration > 12 * 60:
            raise ValidationError("A session cannot exceed 12 hours.")
        ends = starts + timedelta(minutes=duration)
        participants = d.require_positive_int(participants, "participants")
        price_cents = d.require_nonnegative_int(price_cents, "price_cents")
        focus = d.optional_choice(focus, d.CLASS_TYPES, "focus")
        self._check_working_hours(starts, ends)
        if focus:
            self._check_age(member, focus, starts.date())
            self._check_class_safety(focus, instructor, room,
                                     participants, starts.date())
        elif participants > room["capacity"]:
            raise ConflictError("Participants exceed room capacity.")
        if self._setting_int("waiver_required") and \
                not self.waiver_valid_on(member, starts.date()):
            raise ConflictError("No signed, in-date waiver on file.")
        self._check_availability(instructor_id, starts, ends)
        self._resource_conflicts(instructor_id, room_id, starts, ends)
        overlap = self.store.one(
            "SELECT b.id FROM bookings b JOIN class_sessions s "
            "ON s.id = b.session_id WHERE b.member_id = ? "
            "AND b.status = 'booked' AND b.attendance != 'excused' "
            "AND s.starts_at < ? AND ? < s.ends_at",
            (member_id, ends.isoformat(timespec="seconds"),
             starts.isoformat(timespec="seconds")))
        if overlap:
            raise ConflictError(
                "Member has an overlapping class booking.")
        private_overlap = self.store.one(
            "SELECT id FROM private_sessions WHERE member_id = ? "
            "AND status = 'scheduled' AND starts_at < ? "
            "AND ? < ends_at",
            (member_id, ends.isoformat(timespec="seconds"),
             starts.isoformat(timespec="seconds")))
        if private_overlap:
            raise ConflictError(
                "Member already has an overlapping private session.")
        self._check_member_workshop_overlap(
            member_id, starts.isoformat(timespec="seconds"),
            ends.isoformat(timespec="seconds"))
        invoice_id = self._insert_invoice(
            member_id, "private",
            f"Private session {starts.date().isoformat()}"
            + (f" ({focus})" if focus else ""),
            price_cents, self._today().isoformat())
        cur = self.store.conn.execute(
            "INSERT INTO private_sessions(member_id, instructor_id, "
            "room_id, focus, starts_at, ends_at, participants, "
            "price_cents, status, invoice_id, notes, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?)",
            (member_id, instructor_id, room_id, focus,
             starts.isoformat(timespec="seconds"),
             ends.isoformat(timespec="seconds"), participants,
             price_cents, invoice_id, d.optional_text(notes, "notes"),
             self._now(now).isoformat(timespec="seconds")))
        return self._get("private_sessions", cur.lastrowid,
                         "private session")

    def list_private_sessions(self, member_id=None, instructor_id=None,
                              status=None):
        sql = "SELECT * FROM private_sessions WHERE 1 = 1"
        params = []
        if member_id is not None:
            sql += " AND member_id = ?"
            params.append(member_id)
        if instructor_id is not None:
            sql += " AND instructor_id = ?"
            params.append(instructor_id)
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.PRIVATE_STATUSES,
                                           "status"))
        return self.store.all(sql + " ORDER BY starts_at, id", params)

    @_mutating
    def complete_private_session(self, private_id, now=None):
        row = self._get("private_sessions", private_id, "private session")
        if row["status"] != "scheduled":
            raise ConflictError(f"Session is already {row['status']}.")
        if self._now(now) < d.parse_datetime(row["ends_at"]):
            raise ConflictError(
                "A private session cannot complete before it ends.")
        self.store.conn.execute(
            "UPDATE private_sessions SET status = 'completed' "
            "WHERE id = ?", (private_id,))
        self._snapshot_pay("private_sessions", private_id,
                           row["instructor_id"])
        return self._get("private_sessions", private_id, "private session")

    @_mutating
    def cancel_private_session(self, private_id, now=None):
        row = self._get("private_sessions", private_id, "private session")
        if row["status"] == "completed":
            raise ConflictError("A completed session cannot cancel.")
        if row["status"] == "cancelled":
            return row
        now_dt = self._now(now)
        starts = d.parse_datetime(row["starts_at"])
        outcome = d.cancellation_outcome(
            starts, now_dt, self._setting_int("free_cancel_hours"))
        self.store.conn.execute(
            "UPDATE private_sessions SET status = 'cancelled' "
            "WHERE id = ?", (private_id,))
        invoice_result = ""
        if row["invoice_id"]:
            invoice = self.get_invoice(row["invoice_id"])
            if outcome == "free" and invoice["settled_cents"] == 0 \
                    and invoice["status"] in ("open", "paid"):
                self.void_invoice(invoice["id"])
                invoice_result = "voided_unpaid"
            elif outcome == "free" and invoice["status"] == "open":
                self.write_off_invoice(invoice["id"])
                invoice_result = "written_off_remainder"
            elif outcome == "free":
                invoice_result = "paid_refundable"
            else:
                invoice_result = "late_cancel_invoice_stands"
        result = self._get("private_sessions", private_id,
                           "private session")
        result["cancellation_outcome"] = outcome
        result["invoice"] = invoice_result
        return result

    @_mutating
    def add_workshop(self, title, instructor_id, room_id, starts_at,
                     duration_minutes=120, class_type="hatha",
                     level="all_levels", capacity=None, price_cents=0,
                     description="", now=None):
        title = d.require_text(title, "title", 200)
        instructor = self.get_instructor(instructor_id)
        room = self.get_room(room_id)
        if not instructor["active"] or not room["active"]:
            raise ConflictError("Instructor/room is not active.")
        starts = d.parse_datetime(starts_at, "starts_at")
        if starts <= self._now(now):
            raise ConflictError(
                "Workshops cannot be created in the past.")
        duration = d.require_positive_int(duration_minutes,
                                          "duration_minutes")
        if duration > 12 * 60:
            raise ValidationError("A workshop cannot exceed 12 hours.")
        ends = starts + timedelta(minutes=duration)
        class_type = d.require_choice(class_type, d.CLASS_TYPES,
                                      "class_type")
        level = d.require_choice(level, d.LEVELS, "level")
        if capacity is None:
            capacity = room["capacity"]
        capacity = d.require_positive_int(capacity, "capacity")
        price_cents = d.require_nonnegative_int(price_cents, "price_cents")
        self._check_working_hours(starts, ends)
        self._check_class_safety(class_type, instructor, room, capacity,
                                 starts.date())
        self._check_availability(instructor_id, starts, ends)
        self._resource_conflicts(instructor_id, room_id, starts, ends)
        cur = self.store.conn.execute(
            "INSERT INTO workshops(title, instructor_id, room_id, "
            "class_type, level, starts_at, ends_at, capacity, "
            "price_cents, status, description, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?)",
            (title, instructor_id, room_id, class_type, level,
             starts.isoformat(timespec="seconds"),
             ends.isoformat(timespec="seconds"), capacity, price_cents,
             d.optional_text(description, "description"),
             self._now().isoformat(timespec="seconds")))
        return self.get_workshop(cur.lastrowid)

    def get_workshop(self, workshop_id):
        row = self._get("workshops", workshop_id, "workshop")
        row["tickets_sold"] = self.store.scalar(
            "SELECT COALESCE(SUM(quantity), 0) FROM workshop_tickets "
            "WHERE workshop_id = ? AND status = 'sold'", (workshop_id,))
        row["places_left"] = max(0, row["capacity"] - row["tickets_sold"])
        return row

    def list_workshops(self, status=None):
        sql = "SELECT id FROM workshops WHERE 1 = 1"
        params = []
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.WORKSHOP_STATUSES,
                                           "status"))
        return [self.get_workshop(r["id"]) for r in self.store.all(
            sql + " ORDER BY starts_at, id", params)]

    @_mutating
    def sell_workshop_tickets(self, workshop_id, quantity, member_id=None,
                              buyer_name="", sold_on=None, now=None):
        workshop = self.get_workshop(workshop_id)
        quantity = d.require_positive_int(quantity, "quantity")
        if workshop["status"] != "scheduled":
            raise ConflictError(
                f"A {workshop['status']} workshop sells no tickets.")
        starts = d.parse_datetime(workshop["starts_at"])
        if starts <= self._now(now):
            raise ConflictError(
                "That workshop has already started; tickets are no "
                "longer sold.")
        # Safety is re-checked at sale time against current room /
        # instructor / certification state, exactly as at booking.
        instructor = self.get_instructor(workshop["instructor_id"])
        room = self.get_room(workshop["room_id"])
        if not instructor["active"] or not room["active"]:
            raise ConflictError(
                "The instructor/room for this workshop is no longer "
                "active.")
        self._check_class_safety(
            workshop["class_type"], instructor, room,
            workshop["capacity"], starts.date())
        if quantity > workshop["places_left"]:
            raise ConflictError(
                f"Only {workshop['places_left']} place(s) left; "
                "overselling rejected.")
        buyer_name = d.optional_text(buyer_name, "buyer_name", 200)
        if member_id is not None:
            member = self.get_member(member_id)
            if member["status"] != "active":
                raise ConflictError(
                    f"A {member['status']} member cannot buy tickets.")
            if not d.level_allows(member["level"], workshop["level"]):
                raise ConflictError(
                    f"This workshop is pitched at "
                    f"{workshop['level']} level; member level is "
                    f"{member['level']}.")
            self._check_age(member, workshop["class_type"],
                            starts.date())
            if self._setting_int("waiver_required") and \
                    not self.waiver_valid_on(member, starts.date()):
                raise ConflictError(
                    "No signed, in-date waiver on file for the "
                    "workshop date.")
            overlap = self.store.one(
                "SELECT b.id FROM bookings b JOIN class_sessions s "
                "ON s.id = b.session_id WHERE b.member_id = ? "
                "AND b.status = 'booked' "
                "AND b.attendance != 'excused' "
                "AND s.status = 'scheduled' AND s.starts_at < ? "
                "AND ? < s.ends_at",
                (member_id, workshop["ends_at"], workshop["starts_at"]))
            if overlap:
                raise ConflictError(
                    "Member has an overlapping class booking.")
            private_overlap = self.store.one(
                "SELECT id FROM private_sessions WHERE member_id = ? "
                "AND status = 'scheduled' AND starts_at < ? "
                "AND ? < ends_at",
                (member_id, workshop["ends_at"], workshop["starts_at"]))
            if private_overlap:
                raise ConflictError(
                    "Member has an overlapping private session.")
            self._check_member_workshop_overlap(
                member_id, workshop["starts_at"], workshop["ends_at"],
                exclude_workshop_id=workshop_id)
            buyer_name = buyer_name or member["name"]
        if not buyer_name:
            raise ValidationError(
                "A ticket sale needs a member or a buyer name.")
        sold = self._today(sold_on)
        if sold > self._today():
            raise ValidationError("sold_on cannot be in the future.")
        total = workshop["price_cents"] * quantity
        invoice_id = self._insert_invoice(
            member_id, "workshop",
            f"{quantity} ticket(s): {workshop['title']}", total,
            sold.isoformat())
        cur = self.store.conn.execute(
            "INSERT INTO workshop_tickets(workshop_id, member_id, "
            "buyer_name, quantity, unit_price_cents, total_cents, "
            "status, invoice_id, sold_on) "
            "VALUES (?, ?, ?, ?, ?, ?, 'sold', ?, ?)",
            (workshop_id, member_id, buyer_name, quantity,
             workshop["price_cents"], total, invoice_id,
             sold.isoformat()))
        return self.store.one(
            "SELECT * FROM workshop_tickets WHERE id = ?",
            (cur.lastrowid,))

    def list_workshop_tickets(self, workshop_id):
        self.get_workshop(workshop_id)
        return self.store.all(
            "SELECT * FROM workshop_tickets WHERE workshop_id = ? "
            "ORDER BY id", (workshop_id,))

    @_mutating
    def cancel_workshop_ticket(self, ticket_id, refund=False):
        ticket = self._get("workshop_tickets", ticket_id, "ticket sale")
        if ticket["status"] != "sold":
            raise ConflictError(f"Ticket sale is already "
                                f"{ticket['status']}.")
        invoice = self.get_invoice(ticket["invoice_id"]) \
            if ticket["invoice_id"] else None
        if invoice and invoice["settled_cents"] > 0 and not refund:
            raise ConflictError(
                "Paid tickets need an explicit refund to release.")
        status = "cancelled"
        if invoice and invoice["refundable_cents"] > 0 and refund:
            self.refund_payment(invoice["id"],
                                invoice["refundable_cents"])
            status = "refunded"
        # Release the ticket before settling its invoice so the
        # invoice void guard sees no live entitlement.
        self.store.conn.execute(
            "UPDATE workshop_tickets SET status = ? WHERE id = ?",
            (status, ticket_id))
        if invoice:
            refreshed = self.get_invoice(invoice["id"])
            if refreshed["settled_cents"] == 0 and \
                    refreshed["status"] in ("open", "paid"):
                self.void_invoice(invoice["id"])
            elif refreshed["status"] == "open":
                self.write_off_invoice(invoice["id"])
        return self.store.one(
            "SELECT * FROM workshop_tickets WHERE id = ?", (ticket_id,))

    @_mutating
    def set_workshop_status(self, workshop_id, status, now=None):
        workshop = self.get_workshop(workshop_id)
        status = d.require_choice(status, ("completed", "cancelled"),
                                  "status")
        if workshop["status"] != "scheduled":
            raise ConflictError(
                f"Workshop is already {workshop['status']} (terminal).")
        if status == "completed" and \
                self._now(now) < d.parse_datetime(workshop["ends_at"]):
            raise ConflictError(
                "A workshop cannot complete before it ends.")
        self.store.conn.execute(
            "UPDATE workshops SET status = ? WHERE id = ?",
            (status, workshop_id))
        if status == "completed":
            self._snapshot_pay("workshops", workshop_id,
                               workshop["instructor_id"])
        result = self.get_workshop(workshop_id)
        if status == "cancelled":
            outstanding = []
            for ticket in self.list_workshop_tickets(workshop_id):
                if ticket["status"] == "sold" and ticket["invoice_id"]:
                    invoice = self.get_invoice(ticket["invoice_id"])
                    if invoice["refundable_cents"] > 0 or \
                            invoice["balance_cents"] > 0:
                        outstanding.append({
                            "ticket_id": ticket["id"],
                            "buyer_name": ticket["buyer_name"],
                            "refundable_cents":
                                invoice["refundable_cents"],
                            "balance_cents": invoice["balance_cents"]})
            result["outstanding_tickets"] = outstanding
        return result

    # ----------------------------------------------------- retail/rentals
    @_mutating
    def add_product(self, sku, name, price_cents, category="other",
                    stock_qty=0, low_stock_qty=0, active=True):
        sku = d.require_text(sku, "sku", 100)
        name = d.require_text(name, "name", 200)
        price_cents = d.require_nonnegative_int(price_cents, "price_cents")
        category = d.require_choice(category, d.PRODUCT_CATEGORIES,
                                    "category")
        stock_qty = d.require_nonnegative_int(stock_qty, "stock_qty")
        low_stock_qty = d.require_nonnegative_int(low_stock_qty,
                                                  "low_stock_qty")
        active = int(d.require_bool(active, "active"))
        if self.store.one(
                "SELECT id FROM products WHERE lower(sku) = lower(?)",
                (sku,)):
            raise ConflictError(f"SKU {sku!r} already exists.")
        cur = self.store.conn.execute(
            "INSERT INTO products(sku, name, category, price_cents, "
            "stock_qty, low_stock_qty, active) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sku, name, category, price_cents, stock_qty, low_stock_qty,
             active))
        return self.get_product(cur.lastrowid)

    def get_product(self, product_id):
        row = self._get("products", product_id, "product")
        row["low_stock"] = bool(row["active"] and
                                row["stock_qty"] <= row["low_stock_qty"])
        return row

    @_mutating
    def update_product(self, product_id, **fields):
        current = self._get("products", product_id, "product")
        allowed = {"name", "category", "price_cents", "stock_qty",
                   "low_stock_qty", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown product fields: {sorted(unknown)}.")
        merged = dict(current, **fields)
        merged["name"] = d.require_text(merged["name"], "name", 200)
        merged["category"] = d.require_choice(
            merged["category"], d.PRODUCT_CATEGORIES, "category")
        for key in ("price_cents", "stock_qty", "low_stock_qty"):
            merged[key] = d.require_nonnegative_int(merged[key], key)
        merged["active"] = int(d.require_bool(merged["active"], "active"))
        cols = sorted(allowed)
        self.store.conn.execute(
            f"UPDATE products SET {', '.join(c + ' = ?' for c in cols)} "
            "WHERE id = ?", [merged[c] for c in cols] + [product_id])
        return self.get_product(product_id)

    def list_products(self, active_only=False, low_stock_only=False):
        rows = [self.get_product(r["id"]) for r in self.store.all(
            "SELECT id FROM products ORDER BY category, name, id")]
        if active_only:
            rows = [r for r in rows if r["active"]]
        if low_stock_only:
            rows = [r for r in rows if r["low_stock"]]
        return rows

    @_mutating
    def sell_products(self, items, member_id=None, buyer_name="",
                      sold_on=None):
        """items: list of (product_id, quantity) or dicts."""
        if isinstance(items, (str, bytes, dict)) or \
                not hasattr(items, "__iter__"):
            raise ValidationError(
                "items must be a list of (product_id, quantity) "
                "pairs or dicts.")
        items = list(items)
        if not items:
            raise ValidationError("A sale needs at least one item.")
        buyer_name = d.optional_text(buyer_name, "buyer_name", 200)
        if member_id is not None:
            member = self.get_member(member_id)
            buyer_name = buyer_name or member["name"]
        if not buyer_name:
            raise ValidationError("A sale needs a member or buyer name.")
        normalized = {}
        for item in items:
            if isinstance(item, dict):
                product_id, quantity = item.get("product_id"), \
                    item.get("quantity")
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                product_id, quantity = item
            else:
                raise ValidationError(
                    "Each sale item must be a (product_id, quantity) "
                    "pair or a dict with product_id/quantity.")
            d.require_positive_int(product_id, "product_id")
            quantity = d.require_positive_int(quantity, "quantity")
            normalized[product_id] = normalized.get(product_id, 0) + \
                quantity
        lines = []
        subtotal = 0
        for product_id, quantity in normalized.items():
            product = self.get_product(product_id)
            if not product["active"]:
                raise ConflictError(
                    f"Product {product['sku']} is not active.")
            if quantity > product["stock_qty"]:
                raise ConflictError(
                    f"Only {product['stock_qty']} of {product['name']} "
                    "in stock; overselling rejected.")
            lines.append((product, quantity))
            subtotal += product["price_cents"] * quantity
        sold = self._today(sold_on)
        if sold > self._today():
            raise ValidationError("sold_on cannot be in the future.")
        invoice_id = self._insert_invoice(
            member_id, "retail", "Retail sale", subtotal,
            sold.isoformat())
        invoice = self.get_invoice(invoice_id)
        cur = self.store.conn.execute(
            "INSERT INTO sales(member_id, buyer_name, sold_on, "
            "total_cents, invoice_id) VALUES (?, ?, ?, ?, ?)",
            (member_id, buyer_name, sold.isoformat(),
             invoice["total_cents"], invoice_id))
        sale_id = cur.lastrowid
        for product, quantity in lines:
            self.store.conn.execute(
                "INSERT INTO sale_items(sale_id, product_id, quantity, "
                "unit_price_cents) VALUES (?, ?, ?, ?)",
                (sale_id, product["id"], quantity, product["price_cents"]))
            self.store.conn.execute(
                "UPDATE products SET stock_qty = stock_qty - ? "
                "WHERE id = ?", (quantity, product["id"]))
        return self.get_sale(sale_id)

    def get_sale(self, sale_id):
        row = self._get("sales", sale_id, "sale")
        row["items"] = self.store.all(
            "SELECT si.*, p.sku, p.name FROM sale_items si "
            "JOIN products p ON p.id = si.product_id "
            "WHERE si.sale_id = ? ORDER BY si.id", (sale_id,))
        return row

    def list_sales(self, member_id=None):
        sql = "SELECT id FROM sales WHERE 1 = 1"
        params = []
        if member_id is not None:
            sql += " AND member_id = ?"
            params.append(member_id)
        return [self.get_sale(r["id"]) for r in self.store.all(
            sql + " ORDER BY sold_on, id", params)]

    def _prop_unavailable(self, kind):
        rented = self.store.scalar(
            "SELECT COALESCE(SUM(quantity), 0) FROM rentals "
            "WHERE prop_kind = ? AND status = 'active'", (kind,))
        # Damaged returns are quarantined (damage_notes marks them)
        # until repaired/replaced via a total_qty increase. Lost
        # units decrement total_qty at return time.
        damaged = self.store.scalar(
            "SELECT COALESCE(SUM(quantity), 0) FROM rentals "
            "WHERE prop_kind = ? AND status = 'returned' "
            "AND damage_notes != ''", (kind,))
        return rented, damaged

    def list_prop_types(self):
        rows = self.store.all("SELECT * FROM prop_types ORDER BY kind")
        for row in rows:
            rented, damaged = self._prop_unavailable(row["kind"])
            row["rented_out"] = rented
            row["damaged_quarantined"] = damaged
            row["available"] = max(
                0, row["total_qty"] - rented - damaged)
        return rows

    @_mutating
    def update_prop_type(self, kind, total_qty=None, deposit_cents=None,
                         rental_cents=None):
        kind = d.require_choice(kind, d.PROP_KINDS, "kind")
        current = self.store.one(
            "SELECT * FROM prop_types WHERE kind = ?", (kind,))
        merged = dict(current)
        for key, value in (("total_qty", total_qty),
                           ("deposit_cents", deposit_cents),
                           ("rental_cents", rental_cents)):
            if value is not None:
                merged[key] = d.require_nonnegative_int(value, key)
        rented, damaged = self._prop_unavailable(kind)
        if merged["total_qty"] < rented + damaged:
            raise ConflictError(
                f"{rented} {kind}(s) are rented out and {damaged} "
                "quarantined damaged; total cannot drop below that.")
        self.store.conn.execute(
            "UPDATE prop_types SET total_qty = ?, deposit_cents = ?, "
            "rental_cents = ? WHERE kind = ?",
            (merged["total_qty"], merged["deposit_cents"],
             merged["rental_cents"], kind))
        return [r for r in self.list_prop_types()
                if r["kind"] == kind][0]

    @_mutating
    def rent_prop(self, member_id, prop_kind, quantity=1, rented_on=None,
                  due_on=None):
        member = self.get_member(member_id)
        if member["status"] != "active":
            raise ConflictError("A non-active member cannot rent props.")
        prop_kind = d.require_choice(prop_kind, d.PROP_KINDS, "prop_kind")
        quantity = d.require_positive_int(quantity, "quantity")
        prop = [r for r in self.list_prop_types()
                if r["kind"] == prop_kind][0]
        if quantity > prop["available"]:
            raise ConflictError(
                f"Only {prop['available']} {prop_kind}(s) available "
                "to rent.")
        rented = self._today(rented_on)
        if rented > self._today():
            raise ValidationError("rented_on cannot be in the future.")
        due = d.parse_date(due_on, "due_on") if due_on \
            else rented + timedelta(days=1)
        if due < rented:
            raise ValidationError("due_on is before rented_on.")
        deposit = prop["deposit_cents"] * quantity
        fee = prop["rental_cents"] * quantity
        invoice_id = self._insert_invoice(
            member_id, "rental",
            f"Prop rental: {quantity} x {prop_kind} "
            f"(deposit {deposit} held separately)",
            fee, rented.isoformat())
        cur = self.store.conn.execute(
            "INSERT INTO rentals(member_id, prop_kind, quantity, "
            "rented_on, due_on, status, deposit_cents, "
            "rental_invoice_id) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
            (member_id, prop_kind, quantity, rented.isoformat(),
             due.isoformat(), deposit, invoice_id))
        return self._get("rentals", cur.lastrowid, "rental")

    def list_rentals(self, member_id=None, status=None):
        sql = "SELECT * FROM rentals WHERE 1 = 1"
        params = []
        if member_id is not None:
            sql += " AND member_id = ?"
            params.append(member_id)
        if status:
            sql += " AND status = ?"
            params.append(d.require_choice(status, d.RENTAL_STATUSES,
                                           "status"))
        return self.store.all(sql + " ORDER BY rented_on, id", params)

    @_mutating
    def return_prop(self, rental_id, returned_on=None, damage_fee_cents=0,
                    damage_notes="", lost=False):
        rental = self._get("rentals", rental_id, "rental")
        if rental["status"] != "active":
            raise ConflictError(
                f"A {rental['status']} rental cannot be returned.")
        damage_fee_cents = d.require_nonnegative_int(
            damage_fee_cents, "damage_fee_cents")
        returned = self._today(returned_on)
        if returned < d.parse_date(rental["rented_on"]):
            raise ValidationError("returned_on is before rented_on.")
        late_days = max(0, (returned -
                            d.parse_date(rental["due_on"])).days)
        late_fee = late_days * self._setting_int(
            "rental_late_fee_cents_per_day") * rental["quantity"]
        taxable_fees = damage_fee_cents + late_fee
        # A forfeited deposit is a gross amount: it must cover the
        # lost item exactly, not attract VAT on top of itself. The
        # lost-item subtotal is grossed down so subtotal+tax on it
        # does not exceed the deposit (any few-cents remainder is
        # refunded with the rest of the deposit).
        fees = taxable_fees
        lost_subtotal = 0
        if lost:
            tax_rate = self._setting_int("tax_rate_bps")
            deposit = rental["deposit_cents"]
            estimate = (deposit * 10000) // (10000 + tax_rate) \
                if tax_rate else deposit
            best = 0
            for candidate in range(max(0, estimate - 3),
                                   estimate + 4):
                total = candidate + d.tax_cents(candidate, tax_rate)
                if total <= deposit and candidate > best:
                    best = candidate
            lost_subtotal = best
            fees = taxable_fees + lost_subtotal
        fee_invoice_id = None
        deposit_applied = 0
        if fees > 0:
            fee_invoice_id = self._insert_invoice(
                rental["member_id"], "fee",
                f"Prop rental fees ({rental['prop_kind']}): "
                f"late {late_fee}, damage {damage_fee_cents}"
                + (", lost item (deposit forfeited)" if lost else ""),
                fees, returned.isoformat())
            deposit_applied = min(rental["deposit_cents"],
                                  self.get_invoice(fee_invoice_id)
                                  ["total_cents"])
            if deposit_applied > 0:
                self.store.conn.execute(
                    "INSERT INTO payments(invoice_id, kind, method, "
                    "amount_cents, paid_on, note, created_at) "
                    "VALUES (?, 'deposit_applied', 'cash', ?, ?, ?, ?)",
                    (fee_invoice_id, deposit_applied,
                     returned.isoformat(), "deposit applied to fees",
                     self._now().isoformat(timespec="seconds")))
                self._refresh_invoice_status(fee_invoice_id)
        refunded = rental["deposit_cents"] - deposit_applied
        notes = d.optional_text(damage_notes, "damage_notes")
        if damage_fee_cents > 0 and not notes and not lost:
            notes = "Damaged on return (quarantined)."
        self.store.conn.execute(
            "UPDATE rentals SET status = ?, returned_on = ?, "
            "deposit_refunded_cents = ?, fee_invoice_id = ?, "
            "damage_notes = ? WHERE id = ?",
            ("lost" if lost else "returned", returned.isoformat(),
             refunded, fee_invoice_id, notes, rental_id))
        if lost:
            # The unit is gone: inventory shrinks, so it can never
            # silently re-enter the rentable pool.
            self.store.conn.execute(
                "UPDATE prop_types SET total_qty = "
                "MAX(0, total_qty - ?) WHERE kind = ?",
                (rental["quantity"], rental["prop_kind"]))
        result = self._get("rentals", rental_id, "rental")
        result["late_days"] = late_days
        result["fees_cents"] = fees
        result["deposit_applied_cents"] = deposit_applied
        # The deposit refund is reported gross; the rental-fee
        # balance still owed is shown alongside so the net position
        # is never hidden.
        rental_balance = 0
        if rental["rental_invoice_id"]:
            rental_balance = self.get_invoice(
                rental["rental_invoice_id"])["balance_cents"]
        result["rental_balance_cents"] = rental_balance
        result["net_deposit_position_cents"] = refunded - rental_balance
        return result

    # --------------------------------------------------------------- seed
    @_mutating
    def seed_demo(self, data):
        """Seed fictional demo data; idempotent (second run no-op)."""
        if self.store.scalar("SELECT COUNT(*) FROM members"):
            return {"seeded": False, "reason": "members already exist"}
        if not isinstance(data, dict):
            raise ValidationError("Demo data must be a JSON object.")
        for key, value in (data.get("settings") or {}).items():
            self.update_settings({key: value})
        rooms = {}
        for item in data.get("rooms", []):
            rooms[item["name"]] = self.add_room(**item)["id"]
        instructors = {}
        for item in data.get("instructors", []):
            item = dict(item)
            certs = item.pop("certifications", [])
            instructors[item["name"]] = self.add_instructor(**item)["id"]
            for cert in certs:
                self.add_certification(instructors[item["name"]], **cert)
        plans = {}
        for item in data.get("plans", []):
            plans[item["name"]] = self.add_plan(**item)["id"]
        members = {}
        for item in data.get("members", []):
            members[item["name"]] = self.add_member(**item)["id"]
        for item in data.get("enrollments", []):
            item = dict(item)
            self.enroll(members[item.pop("member")],
                        plans[item.pop("plan")], **item)
        for item in data.get("slots", []):
            item = dict(item)
            item["instructor_id"] = instructors[item.pop("instructor")]
            item["room_id"] = rooms[item.pop("room")]
            self.add_timetable_slot(**item)
        for item in data.get("products", []):
            self.add_product(**item)
        return {"seeded": True, "rooms": len(rooms),
                "instructors": len(instructors), "plans": len(plans),
                "members": len(members)}
