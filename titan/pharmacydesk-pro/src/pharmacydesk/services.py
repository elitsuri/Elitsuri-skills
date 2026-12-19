"""Business services for PharmacyDesk Pro.

All mutating methods run inside ``store.transaction()`` so a failure at any
step rolls the whole operation back. Money inputs are decimal strings and
are stored as integer cents; quantities are integers. Every method returns
plain dicts (or lists of dicts / ints where the spec says so).

Safety rules enforced here, with no exceptions:

- FEFO allocation: sellable batches are consumed earliest-expiry first
  (ties broken by batch id). Expired, quarantined and recalled batches are
  never sold. A batch expiring on the sale date is still sellable that day.
- Prescription and controlled products require a valid prescription that
  belongs to the customer, contains the product, and has enough remaining
  quantity. Controlled products also require an identified customer.
- Allergy guard: a sale is refused when the customer's allergy text matches
  the product name or manufacturer as a whole word (case-insensitive,
  diacritic- and zero-width-insensitive).
- Insufficient sellable stock aborts and rolls back the entire sale.
- Category drives safety flags: a ``controlled`` category product is always
  controlled and prescription-required, and a ``prescription`` category
  product always requires a prescription, whatever flags were passed.
- Operational dates (sale, refill and payment dates) must be within one
  day in the future and 366 days in the past relative to today; this stops
  back-dated or far-future records from corrupting stock and reports.
  FEFO only allocates batches already received on the sale date.
- While a draft stock count is open, batches in that count cannot be sold,
  received into (merge), adjusted or returned to by a void; complete the
  count first. This keeps the counted snapshot reconcilable.
- Refills start a new dispensing cycle. Voiding a sale only restores
  prescription quantity when the sale belongs to the current cycle, so
  voiding a pre-refill sale can never steal quantity from the new cycle.
"""

import re
import sqlite3
import unicodedata
from datetime import date as _date
from datetime import timedelta as _timedelta

from .domain import (
    BATCH_STATUSES,
    CATEGORIES,
    MAX_CENTS,
    PAYMENT_METHODS,
    PO_STATUSES,
    PRESCRIPTION_STATUSES,
    RECALL_STATUSES,
    SALE_STATUSES,
    add_days,
    format_cents,
    parse_money_to_cents,
    percent_of_cents,
    today_iso,
    validate_bool,
    validate_choice,
    validate_date,
    validate_email,
    validate_int,
    validate_text,
)
from .errors import ConflictError, NotFoundError, ValidationError

_MAX_QTY = 10 ** 9
_MAX_ID = 10 ** 12
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_WORD_RE = re.compile(r"[a-z0-9]+")

# Dosage-form words that must not trigger the allergy guard on their own
# (an allergy to "tablets" in general is not product-specific, and matching
# these would block almost every sale).
_GENERIC_WORDS = frozenset(
    (
        "mg", "mcg", "g", "ml", "iu", "tablet", "tablets", "capsule",
        "capsules", "caplet", "caplets", "syrup", "cream", "ointment",
        "drops", "drop", "solution", "suspension", "extended", "release",
        "chewable", "effervescent", "injection", "spray", "gel", "lotion",
        "powder", "pack", "box", "unit", "units",
    )
)


_ZERO_WIDTH = frozenset("\u200b\u200c\u200d\ufeff\u00ad")


def _tokens(text):
    """Normalised whole-word tokens of *text* for the allergy guard.

    NFKD decomposition with combining marks stripped makes accented and
    unaccented spellings match (for example "Penicillín" and "penicillin"),
    and zero-width characters are removed so they cannot split a word to
    evade the guard.
    """
    decomposed = unicodedata.normalize("NFKD", (text or "").casefold())
    cleaned = "".join(
        char for char in decomposed
        if char not in _ZERO_WIDTH
        and not unicodedata.combining(char)
        and unicodedata.category(char) not in ("Mn", "Cf")
    )
    tokens = set()
    for word in _WORD_RE.findall(cleaned):
        if word.isdigit() or len(word) < 3 or word in _GENERIC_WORDS:
            continue
        # Crude singularisation so "peanuts" matches "peanut" both ways.
        if len(word) > 3 and word.endswith("s"):
            word = word[:-1]
        tokens.add(word)
    return tokens


class PharmacyService:
    """All pharmacy operations, backed by a :class:`~.store.Store`."""

    def __init__(self, store):
        self.store = store

    # ------------------------------------------------------------------
    # Low-level store helpers (tolerant of the exact helper flavour)
    # ------------------------------------------------------------------
    def _connection(self):
        for attr in ("conn", "connection", "db", "_conn", "_connection"):
            conn = getattr(self.store, attr, None)
            if conn is not None and hasattr(conn, "execute"):
                return conn
        return None

    def _execute(self, sql, params=()):
        execute = getattr(self.store, "execute", None)
        if callable(execute):
            return execute(sql, tuple(params))
        conn = self._connection()
        if conn is None:
            raise RuntimeError("store provides no execute helper or connection")
        return conn.execute(sql, tuple(params))

    def _one(self, sql, params=()):
        one = getattr(self.store, "one", None)
        if callable(one):
            row = one(sql, tuple(params))
        else:
            row = self._execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def _all(self, sql, params=()):
        all_rows = getattr(self.store, "all", None)
        if callable(all_rows):
            rows = all_rows(sql, tuple(params))
        else:
            rows = self._execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def _insert(self, sql, params=()):
        cursor = self._execute(sql, params)
        lastrowid = getattr(cursor, "lastrowid", None)
        if lastrowid:
            return int(lastrowid)
        row = self._one("SELECT last_insert_rowid() AS id")
        return int(row["id"])

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _id(value, field="id"):
        return validate_int(value, field, minimum=1, maximum=_MAX_ID)

    @staticmethod
    def _qty(value, field="quantity", minimum=1):
        return validate_int(value, field, minimum=minimum, maximum=_MAX_QTY)

    @staticmethod
    def _date_or_today(value, field):
        if value is None or value == "":
            return today_iso()
        return validate_date(value, field)

    @staticmethod
    def _optional_date(value, field):
        if value is None or value == "":
            return ""
        return validate_date(value, field)

    @staticmethod
    def _operational_date(value, field):
        """Date for a live operation, bounded relative to today.

        Sale, refill and payment dates may be at most one day in the
        future (time-zone / end-of-day tolerance) and at most 366 days
        in the past; anything else is rejected as a data-entry error
        rather than silently rewriting history or future stock.
        """
        result = PharmacyService._date_or_today(value, field)
        parsed = _date(int(result[0:4]), int(result[5:7]), int(result[8:10]))
        today = _date.today()
        if parsed > today + _timedelta(days=1):
            raise ValidationError(
                "%s must not be more than one day in the future" % field)
        if parsed < today - _timedelta(days=366):
            raise ValidationError(
                "%s must not be more than 366 days in the past" % field)
        return result

    def _draft_count_batch_ids(self):
        rows = self._all(
            "SELECT ci.batch_id AS batch_id FROM count_items ci"
            " JOIN stock_counts sc ON sc.id = ci.count_id"
            " WHERE sc.status = 'draft'")
        return {row["batch_id"] for row in rows}

    def _assert_batch_not_in_draft_count(self, batch_id):
        row = self._one(
            "SELECT sc.id AS count_id FROM count_items ci"
            " JOIN stock_counts sc ON sc.id = ci.count_id"
            " WHERE sc.status = 'draft' AND ci.batch_id = ?",
            (batch_id,))
        if row is not None:
            raise ConflictError(
                "batch %s is part of draft stock count %s; complete the"
                " count before changing its stock"
                % (batch_id, row["count_id"]))

    @staticmethod
    def _validate_dob(value):
        """Validate a date of birth.

        Unlike operational dates, a birth date legitimately predates the
        domain ``MIN_YEAR`` (2000), so it gets its own real-date check
        with a 1900 floor instead of ``validate_date``.
        """
        if value is None or value == "":
            return ""
        if not isinstance(value, str) or not re.match(
                r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", value):
            raise ValidationError(
                "date_of_birth must be a date in YYYY-MM-DD format")
        try:
            parsed = _date(int(value[0:4]), int(value[5:7]),
                           int(value[8:10]))
        except ValueError:
            raise ValidationError("date_of_birth is not a real calendar date")
        if not 1900 <= parsed.year <= 2100:
            raise ValidationError(
                "date_of_birth year must be between 1900 and 2100")
        return value

    @staticmethod
    def _like_pattern(search):
        text = validate_text(search, "search", required=False, max_len=200)
        escaped = (
            text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        return "%" + escaped + "%"

    def _require(self, table, row_id, label):
        row = self._one("SELECT * FROM %s WHERE id = ?" % table, (row_id,))
        if row is None:
            raise NotFoundError("%s %s not found" % (label, row_id))
        return row

    def _movement(self, product_id, batch_id, movement_type, delta, reason,
                  ref_type, ref_id, movement_date):
        self._insert(
            "INSERT INTO stock_movements (product_id, batch_id, movement_type,"
            " quantity_delta, reason, ref_type, ref_id, movement_date)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (product_id, batch_id, movement_type, delta, reason, ref_type,
             ref_id, movement_date),
        )

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_settings(self):
        rows = self._all("SELECT key, value FROM settings")
        values = {row["key"]: row["value"] for row in rows}
        return {
            "pharmacy_name": values.get("pharmacy_name", "My Pharmacy"),
            "currency": values.get("currency", "USD"),
            "tax_bp": int(values.get("tax_bp", "0") or 0),
            "expiry_warn_days": int(values.get("expiry_warn_days", "90") or 0),
        }

    def update_settings(self, pharmacy_name=None, currency=None, tax_bp=None,
                        expiry_warn_days=None):
        updates = {}
        if pharmacy_name is not None:
            updates["pharmacy_name"] = validate_text(
                pharmacy_name, "pharmacy_name", max_len=200)
        if currency is not None:
            text = validate_text(currency, "currency", max_len=3)
            if not _CURRENCY_RE.match(text):
                raise ValidationError(
                    "currency must be 3 uppercase letters, e.g. USD")
            updates["currency"] = text
        if tax_bp is not None:
            updates["tax_bp"] = str(validate_int(
                tax_bp, "tax_bp", minimum=0, maximum=10000))
        if expiry_warn_days is not None:
            updates["expiry_warn_days"] = str(validate_int(
                expiry_warn_days, "expiry_warn_days", minimum=0, maximum=3650))
        with self.store.transaction():
            for key, value in updates.items():
                self._execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )
        return self.get_settings()

    # ------------------------------------------------------------------
    # Suppliers
    # ------------------------------------------------------------------
    def add_supplier(self, name, email="", phone="", lead_days=3, notes=""):
        name = validate_text(name, "name", max_len=200)
        email = validate_email(email)
        phone = validate_text(phone, "phone", required=False, max_len=50)
        lead_days = validate_int(lead_days, "lead_days", minimum=0,
                                 maximum=3650)
        notes = validate_text(notes, "notes", required=False, max_len=2000)
        with self.store.transaction():
            supplier_id = self._insert(
                "INSERT INTO suppliers (name, email, phone, lead_days, notes)"
                " VALUES (?, ?, ?, ?, ?)",
                (name, email, phone, lead_days, notes),
            )
            return self._require("suppliers", supplier_id, "supplier")

    def list_suppliers(self, active_only=False):
        active_only = validate_bool(active_only, "active_only")
        sql = "SELECT * FROM suppliers"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name COLLATE NOCASE, id"
        return self._all(sql)

    def get_supplier(self, supplier_id):
        return self._require("suppliers", self._id(supplier_id, "supplier_id"),
                             "supplier")

    def set_supplier_active(self, supplier_id, active):
        supplier_id = self._id(supplier_id, "supplier_id")
        active = validate_bool(active, "active")
        with self.store.transaction():
            self._require("suppliers", supplier_id, "supplier")
            self._execute("UPDATE suppliers SET active = ? WHERE id = ?",
                          (active, supplier_id))
            return self._require("suppliers", supplier_id, "supplier")

    # ------------------------------------------------------------------
    # Products
    # ------------------------------------------------------------------
    def add_product(self, sku, name, price, category="otc", manufacturer="",
                    unit="unit", cost="0", taxable=True,
                    requires_prescription=False, controlled=False,
                    reorder_point=0, notes=""):
        sku = validate_text(sku, "sku", max_len=100)
        name = validate_text(name, "name", max_len=200)
        price_cents = parse_money_to_cents(price)
        category = validate_choice(category, CATEGORIES, "category")
        manufacturer = validate_text(manufacturer, "manufacturer",
                                     required=False, max_len=200)
        unit = validate_text(unit, "unit", max_len=50)
        cost_cents = parse_money_to_cents(cost)
        taxable = validate_bool(taxable, "taxable")
        requires_prescription = validate_bool(
            requires_prescription, "requires_prescription")
        controlled = validate_bool(controlled, "controlled")
        if category == "controlled":
            controlled = 1
        if category in ("controlled", "prescription"):
            requires_prescription = 1
        if controlled:
            # A controlled product always requires a prescription.
            requires_prescription = 1
        reorder_point = validate_int(reorder_point, "reorder_point",
                                     minimum=0, maximum=_MAX_QTY)
        notes = validate_text(notes, "notes", required=False, max_len=2000)
        with self.store.transaction():
            duplicate = self._one(
                "SELECT id FROM products WHERE sku = ? COLLATE NOCASE", (sku,))
            if duplicate is not None:
                raise ConflictError("a product with SKU %r already exists" % sku)
            try:
                product_id = self._insert(
                    "INSERT INTO products (sku, name, category, manufacturer,"
                    " unit, price_cents, cost_cents, taxable,"
                    " requires_prescription, controlled, reorder_point, notes)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (sku, name, category, manufacturer, unit, price_cents,
                     cost_cents, taxable, requires_prescription, controlled,
                     reorder_point, notes),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(
                    "a product with SKU %r already exists" % sku)
            return self._require("products", product_id, "product")

    def list_products(self, search=None, category=None, active_only=False):
        clauses = []
        params = []
        if search:
            pattern = self._like_pattern(search)
            clauses.append(
                "(sku LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\'"
                " OR manufacturer LIKE ? ESCAPE '\\')")
            params.extend([pattern, pattern, pattern])
        if category is not None:
            clauses.append("category = ?")
            params.append(validate_choice(category, CATEGORIES, "category"))
        if validate_bool(active_only, "active_only"):
            clauses.append("active = 1")
        sql = "SELECT * FROM products"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY name COLLATE NOCASE, sku COLLATE NOCASE, id"
        return self._all(sql, params)

    def get_product(self, product_id):
        return self._require("products", self._id(product_id, "product_id"),
                             "product")

    def get_product_by_sku(self, sku):
        sku = validate_text(sku, "sku", max_len=100)
        row = self._one(
            "SELECT * FROM products WHERE sku = ? COLLATE NOCASE", (sku,))
        if row is None:
            raise NotFoundError("product with SKU %r not found" % sku)
        return row

    def update_product_price(self, product_id, price):
        product_id = self._id(product_id, "product_id")
        price_cents = parse_money_to_cents(price)
        with self.store.transaction():
            self._require("products", product_id, "product")
            self._execute(
                "UPDATE products SET price_cents = ? WHERE id = ?",
                (price_cents, product_id))
            return self._require("products", product_id, "product")

    def set_product_active(self, product_id, active):
        product_id = self._id(product_id, "product_id")
        active = validate_bool(active, "active")
        with self.store.transaction():
            self._require("products", product_id, "product")
            self._execute("UPDATE products SET active = ? WHERE id = ?",
                          (active, product_id))
            return self._require("products", product_id, "product")

    def stock_on_hand(self, product_id, on_date=None):
        """Sellable units only: active batches not expired on *on_date*."""
        product_id = self._id(product_id, "product_id")
        on_date = self._date_or_today(on_date, "on_date")
        self._require("products", product_id, "product")
        row = self._one(
            "SELECT COALESCE(SUM(quantity_on_hand), 0) AS total FROM batches"
            " WHERE product_id = ? AND status = 'active' AND expiry_date >= ?"
            " AND received_date <= ?",
            (product_id, on_date, on_date),
        )
        return int(row["total"])

    # ------------------------------------------------------------------
    # Batches
    # ------------------------------------------------------------------
    def _receive_batch(self, product, lot, expiry_date, quantity, supplier_id,
                       cost_cents, received_date):
        """Insert or merge a batch; caller holds the transaction."""
        existing = self._one(
            "SELECT * FROM batches WHERE product_id = ? AND lot = ?"
            " AND expiry_date = ?",
            (product["id"], lot, expiry_date),
        )
        if existing is not None:
            if existing["status"] != "active":
                raise ConflictError(
                    "cannot receive into batch %s: it is %s; use a"
                    " different lot" % (existing["id"], existing["status"]))
            self._assert_batch_not_in_draft_count(existing["id"])
            # Same product + lot + expiry merges into the existing batch.
            self._execute(
                "UPDATE batches SET quantity_received = quantity_received + ?,"
                " quantity_on_hand = quantity_on_hand + ? WHERE id = ?",
                (quantity, quantity, existing["id"]),
            )
            batch_id = existing["id"]
        else:
            batch_id = self._insert(
                "INSERT INTO batches (product_id, supplier_id, lot,"
                " expiry_date, received_date, quantity_received,"
                " quantity_on_hand, cost_cents, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')",
                (product["id"], supplier_id, lot, expiry_date, received_date,
                 quantity, quantity, cost_cents),
            )
        self._movement(product["id"], batch_id, "receive", quantity, "",
                       "batch", batch_id, received_date)
        return self._require("batches", batch_id, "batch")

    def receive_batch(self, product_id, lot, expiry_date, quantity,
                      supplier_id=None, cost=None, received_date=None):
        product_id = self._id(product_id, "product_id")
        lot = validate_text(lot, "lot", max_len=100)
        expiry_date = validate_date(expiry_date, "expiry_date")
        quantity = self._qty(quantity)
        received_date = self._date_or_today(received_date, "received_date")
        if expiry_date < received_date:
            raise ValidationError(
                "expiry_date must not be before received_date")
        if supplier_id is not None:
            supplier_id = self._id(supplier_id, "supplier_id")
        with self.store.transaction():
            product = self._require("products", product_id, "product")
            if supplier_id is not None:
                self._require("suppliers", supplier_id, "supplier")
            cost_cents = (product["cost_cents"] if cost is None
                          else parse_money_to_cents(cost))
            return self._receive_batch(product, lot, expiry_date, quantity,
                                       supplier_id, cost_cents, received_date)

    def list_batches(self, product_id=None, status=None):
        clauses = []
        params = []
        if product_id is not None:
            clauses.append("product_id = ?")
            params.append(self._id(product_id, "product_id"))
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, BATCH_STATUSES, "status"))
        sql = "SELECT * FROM batches"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY expiry_date, id"
        return self._all(sql, params)

    def get_batch(self, batch_id):
        return self._require("batches", self._id(batch_id, "batch_id"),
                             "batch")

    def quarantine_batch(self, batch_id, reason=""):
        batch_id = self._id(batch_id, "batch_id")
        reason = validate_text(reason, "reason", required=False, max_len=500)
        with self.store.transaction():
            batch = self._require("batches", batch_id, "batch")
            if batch["status"] != "active":
                raise ConflictError(
                    "only an active batch can be quarantined (batch is %s)"
                    % batch["status"])
            self._execute(
                "UPDATE batches SET status = 'quarantined' WHERE id = ?",
                (batch_id,))
            self._movement(batch["product_id"], batch_id, "quarantine", 0,
                           reason, "batch", batch_id, today_iso())
            return self._require("batches", batch_id, "batch")

    def release_batch(self, batch_id):
        batch_id = self._id(batch_id, "batch_id")
        with self.store.transaction():
            batch = self._require("batches", batch_id, "batch")
            if batch["status"] != "quarantined":
                raise ConflictError(
                    "only a quarantined batch can be released (batch is %s);"
                    " recalled batches never return to active"
                    % batch["status"])
            self._execute(
                "UPDATE batches SET status = 'active' WHERE id = ?",
                (batch_id,))
            return self._require("batches", batch_id, "batch")

    # ------------------------------------------------------------------
    # Customers
    # ------------------------------------------------------------------
    def add_customer(self, full_name, email="", phone="", date_of_birth="",
                     allergies="", notes=""):
        full_name = validate_text(full_name, "full_name", max_len=200)
        email = validate_email(email)
        phone = validate_text(phone, "phone", required=False, max_len=50)
        date_of_birth = self._validate_dob(date_of_birth)
        if date_of_birth and date_of_birth > today_iso():
            raise ValidationError("date_of_birth must not be in the future")
        allergies = validate_text(allergies, "allergies", required=False,
                                  max_len=2000)
        notes = validate_text(notes, "notes", required=False, max_len=2000)
        with self.store.transaction():
            customer_id = self._insert(
                "INSERT INTO customers (full_name, email, phone,"
                " date_of_birth, allergies, notes) VALUES (?, ?, ?, ?, ?, ?)",
                (full_name, email, phone, date_of_birth, allergies, notes),
            )
            return self._require("customers", customer_id, "customer")

    def list_customers(self, search=None):
        sql = "SELECT * FROM customers"
        params = []
        if search:
            pattern = self._like_pattern(search)
            sql += (" WHERE full_name LIKE ? ESCAPE '\\'"
                    " OR email LIKE ? ESCAPE '\\'"
                    " OR phone LIKE ? ESCAPE '\\'")
            params = [pattern, pattern, pattern]
        sql += " ORDER BY full_name COLLATE NOCASE, id"
        return self._all(sql, params)

    def get_customer(self, customer_id):
        return self._require("customers", self._id(customer_id, "customer_id"),
                             "customer")

    # ------------------------------------------------------------------
    # Prescriptions
    # ------------------------------------------------------------------
    def create_prescription(self, customer_id, prescriber, issued_date,
                            valid_until, items, notes=""):
        customer_id = self._id(customer_id, "customer_id")
        prescriber = validate_text(prescriber, "prescriber", max_len=200)
        issued_date = validate_date(issued_date, "issued_date")
        valid_until = validate_date(valid_until, "valid_until")
        if valid_until < issued_date:
            raise ValidationError("valid_until must not be before issued_date")
        notes = validate_text(notes, "notes", required=False, max_len=2000)
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError(
                "a prescription needs at least one item")
        parsed = []
        seen = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("prescription items must be dicts")
            product_id = self._id(item.get("product_id"), "product_id")
            if product_id in seen:
                raise ValidationError(
                    "duplicate product %s in prescription" % product_id)
            seen.add(product_id)
            quantity = self._qty(
                item.get("quantity", item.get("quantity_prescribed")),
                "quantity")
            dosage = validate_text(item.get("dosage_instructions", ""),
                                   "dosage_instructions", required=False,
                                   max_len=500)
            refills = validate_int(item.get("refills_allowed", 0),
                                   "refills_allowed", minimum=0,
                                   maximum=_MAX_QTY)
            parsed.append((product_id, quantity, dosage, refills))
        with self.store.transaction():
            self._require("customers", customer_id, "customer")
            for product_id, _qty, _dosage, _refills in parsed:
                self._require("products", product_id, "product")
            prescription_id = self._insert(
                "INSERT INTO prescriptions (customer_id, prescriber,"
                " issued_date, valid_until, status, notes)"
                " VALUES (?, ?, ?, ?, 'active', ?)",
                (customer_id, prescriber, issued_date, valid_until, notes),
            )
            for product_id, quantity, dosage, refills in parsed:
                self._insert(
                    "INSERT INTO prescription_items (prescription_id,"
                    " product_id, quantity_prescribed, dosage_instructions,"
                    " refills_allowed) VALUES (?, ?, ?, ?, ?)",
                    (prescription_id, product_id, quantity, dosage, refills),
                )
            return self.get_prescription(prescription_id)

    def get_prescription(self, prescription_id):
        prescription_id = self._id(prescription_id, "prescription_id")
        prescription = self._require("prescriptions", prescription_id,
                                     "prescription")
        prescription["items"] = self._all(
            "SELECT pi.*, p.sku AS product_sku, p.name AS product_name"
            " FROM prescription_items pi"
            " JOIN products p ON p.id = pi.product_id"
            " WHERE pi.prescription_id = ? ORDER BY pi.id",
            (prescription_id,),
        )
        return prescription

    def list_prescriptions(self, customer_id=None, status=None):
        clauses = []
        params = []
        if customer_id is not None:
            clauses.append("customer_id = ?")
            params.append(self._id(customer_id, "customer_id"))
        if status is not None:
            clauses.append("status = ?")
            params.append(
                validate_choice(status, PRESCRIPTION_STATUSES, "status"))
        sql = "SELECT * FROM prescriptions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY issued_date DESC, id DESC"
        return self._all(sql, params)

    def _recompute_prescription_status(self, prescription_id):
        prescription = self._require("prescriptions", prescription_id,
                                     "prescription")
        if prescription["status"] in ("cancelled", "expired"):
            return prescription["status"]
        items = self._all(
            "SELECT * FROM prescription_items WHERE prescription_id = ?",
            (prescription_id,))
        if items and all(item["quantity_dispensed"]
                         >= item["quantity_prescribed"] for item in items):
            status = "dispensed"
        elif any(item["quantity_dispensed"] > 0 for item in items):
            status = "partially_dispensed"
        else:
            status = "active"
        self._execute("UPDATE prescriptions SET status = ? WHERE id = ?",
                      (status, prescription_id))
        return status

    def cancel_prescription(self, prescription_id):
        prescription_id = self._id(prescription_id, "prescription_id")
        with self.store.transaction():
            prescription = self._require("prescriptions", prescription_id,
                                         "prescription")
            if prescription["status"] not in ("active",
                                              "partially_dispensed"):
                raise ConflictError(
                    "only an active prescription can be cancelled"
                    " (prescription is %s)" % prescription["status"])
            row = self._one(
                "SELECT COALESCE(SUM(quantity_dispensed), 0) AS total"
                " FROM prescription_items WHERE prescription_id = ?",
                (prescription_id,))
            if int(row["total"]) != 0:
                raise ConflictError(
                    "a prescription with dispensed items cannot be cancelled")
            self._execute(
                "UPDATE prescriptions SET status = 'cancelled' WHERE id = ?",
                (prescription_id,))
            return self.get_prescription(prescription_id)

    def expire_prescriptions(self, on_date=None):
        on_date = self._date_or_today(on_date, "on_date")
        with self.store.transaction():
            rows = self._all(
                "SELECT id FROM prescriptions"
                " WHERE status IN ('active', 'partially_dispensed')"
                " AND valid_until < ?",
                (on_date,))
            for row in rows:
                self._execute(
                    "UPDATE prescriptions SET status = 'expired' WHERE id = ?",
                    (row["id"],))
            return len(rows)

    def refill_prescription(self, prescription_id, refill_date=None):
        """Start a new dispensing cycle for items that still have refills.

        Only a fully ``dispensed`` prescription can be refilled, and at
        least one item must have refills left. Items with refills left get
        ``refills_used`` incremented and ``quantity_dispensed`` reset to 0;
        items without refills stay dispensed, which leaves the prescription
        ``partially_dispensed`` instead of ``active``.
        """
        prescription_id = self._id(prescription_id, "prescription_id")
        refill_date = self._operational_date(refill_date, "refill_date")
        with self.store.transaction():
            prescription = self._require("prescriptions", prescription_id,
                                         "prescription")
            if refill_date > prescription["valid_until"]:
                raise ConflictError(
                    "prescription expired on %s and cannot be refilled on %s"
                    % (prescription["valid_until"], refill_date))
            if refill_date < prescription["issued_date"]:
                raise ConflictError(
                    "refill_date must not be before the prescription"
                    " issued_date")
            if prescription["status"] != "dispensed":
                raise ConflictError(
                    "only a dispensed prescription can be refilled"
                    " (prescription is %s)" % prescription["status"])
            items = self._all(
                "SELECT * FROM prescription_items WHERE prescription_id = ?"
                " ORDER BY id",
                (prescription_id,))
            refillable = [item for item in items
                          if item["refills_used"] < item["refills_allowed"]]
            if not refillable:
                raise ConflictError(
                    "no refills remain on this prescription")
            for item in refillable:
                self._execute(
                    "UPDATE prescription_items SET refills_used ="
                    " refills_used + 1, quantity_dispensed = 0,"
                    " refill_cycle = refill_cycle + 1 WHERE id = ?",
                    (item["id"],))
            self._recompute_prescription_status(prescription_id)
            return self.get_prescription(prescription_id)

    # ------------------------------------------------------------------
    # Sales
    # ------------------------------------------------------------------
    def _sellable_batches(self, product_id, on_date):
        """FEFO order: earliest expiry first, then lowest batch id."""
        return self._all(
            "SELECT * FROM batches WHERE product_id = ?"
            " AND status = 'active' AND expiry_date >= ?"
            " AND received_date <= ?"
            " AND quantity_on_hand > 0 ORDER BY expiry_date, id",
            (product_id, on_date, on_date),
        )

    def _check_allergy(self, customer, product):
        if customer is None:
            return
        allergy_tokens = _tokens(customer.get("allergies", ""))
        if not allergy_tokens:
            return
        product_tokens = _tokens(product["name"]) | _tokens(
            product.get("manufacturer", ""))
        if allergy_tokens & product_tokens:
            raise ConflictError(
                "allergy guard: customer allergies match product %s"
                % product["name"])

    @staticmethod
    def _parse_payment(payment):
        if payment is None:
            return None
        if not isinstance(payment, dict):
            raise ValidationError("payment must be a dict")
        if "amount" not in payment:
            raise ValidationError("payment amount is required")
        amount_cents = parse_money_to_cents(payment["amount"])
        if amount_cents <= 0:
            raise ValidationError("payment amount must be greater than zero")
        method = validate_choice(payment.get("method", "cash"),
                                 PAYMENT_METHODS, "method")
        reference = validate_text(payment.get("reference", ""), "reference",
                                  required=False, max_len=200)
        return amount_cents, method, reference

    def create_sale(self, items, customer_id=None, prescription_id=None,
                    sale_date=None, payment=None, notes=""):
        sale_date = self._operational_date(sale_date, "sale_date")
        notes = validate_text(notes, "notes", required=False, max_len=2000)
        if customer_id is not None:
            customer_id = self._id(customer_id, "customer_id")
        if prescription_id is not None:
            prescription_id = self._id(prescription_id, "prescription_id")
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError("a sale needs at least one item")
        merged = {}
        order = []
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("sale items must be dicts")
            product_id = self._id(item.get("product_id"), "product_id")
            quantity = self._qty(item.get("quantity"))
            if product_id not in merged:
                merged[product_id] = 0
                order.append(product_id)
            merged[product_id] += quantity
            if merged[product_id] > _MAX_QTY:
                raise ValidationError("quantity is too large")
        parsed_payment = self._parse_payment(payment)

        with self.store.transaction():
            customer = None
            if customer_id is not None:
                customer = self._require("customers", customer_id, "customer")

            prescription = None
            prescription_items = {}
            if prescription_id is not None:
                prescription = self._require("prescriptions", prescription_id,
                                             "prescription")
                if customer_id is None:
                    raise ConflictError(
                        "a prescription sale requires a customer")
                if prescription["customer_id"] != customer_id:
                    raise ConflictError(
                        "prescription does not belong to this customer")
                if prescription["status"] not in ("active",
                                                  "partially_dispensed"):
                    raise ConflictError(
                        "prescription is %s and cannot be dispensed"
                        % prescription["status"])
                if not (prescription["issued_date"] <= sale_date
                        <= prescription["valid_until"]):
                    raise ConflictError(
                        "prescription is not valid on %s" % sale_date)
                for row in self._all(
                        "SELECT * FROM prescription_items"
                        " WHERE prescription_id = ?", (prescription_id,)):
                    prescription_items[row["product_id"]] = row

            # Validate every line and plan FEFO allocation before writing
            # anything, so a failure leaves no partial sale behind.
            lines = []
            subtotal_cents = 0
            taxable_subtotal_cents = 0
            for product_id in order:
                quantity = merged[product_id]
                product = self._require("products", product_id, "product")
                if not product["active"]:
                    raise ConflictError(
                        "product %s is inactive and cannot be sold"
                        % product["name"])
                if product["controlled"] and customer_id is None:
                    raise ConflictError(
                        "controlled product %s requires a customer"
                        % product["name"])
                if product["requires_prescription"] or product["controlled"]:
                    if prescription is None:
                        raise ConflictError(
                            "product %s requires a prescription"
                            % product["name"])
                    if product_id not in prescription_items:
                        raise ConflictError(
                            "prescription does not contain product %s"
                            % product["name"])
                # Every product named on the prescription is limited by
                # its remaining quantity, including non-prescription
                # items, because dispensing increments their dispensed
                # quantity too.
                rx_item = prescription_items.get(product_id)
                if rx_item is not None:
                    remaining = (rx_item["quantity_prescribed"]
                                 - rx_item["quantity_dispensed"])
                    if quantity > remaining:
                        raise ConflictError(
                            "quantity for %s exceeds the remaining prescribed"
                            " quantity (%d)" % (product["name"], remaining))
                self._check_allergy(customer, product)

                allocation = []
                still_needed = quantity
                for batch in self._sellable_batches(product_id, sale_date):
                    if still_needed == 0:
                        break
                    take = min(batch["quantity_on_hand"], still_needed)
                    allocation.append((batch, take))
                    still_needed -= take
                if still_needed > 0:
                    raise ConflictError(
                        "insufficient sellable stock for %s: need %d, have %d"
                        % (product["name"], quantity,
                           quantity - still_needed))
                counted = self._draft_count_batch_ids()
                for batch, _take in allocation:
                    if batch["id"] in counted:
                        raise ConflictError(
                            "batch %s is part of a draft stock count;"
                            " complete the count before selling from it"
                            % batch["id"])
                line_total = product["price_cents"] * quantity
                if line_total > MAX_CENTS:
                    raise ValidationError(
                        "line total for %s exceeds the maximum amount"
                        % product["name"])
                subtotal_cents += line_total
                if subtotal_cents > MAX_CENTS:
                    raise ValidationError(
                        "sale subtotal exceeds the maximum amount")
                if product["taxable"]:
                    taxable_subtotal_cents += line_total
                lines.append((product, quantity, allocation))

            tax_bp = self.get_settings()["tax_bp"]
            tax_cents = percent_of_cents(taxable_subtotal_cents, tax_bp)
            total_cents = subtotal_cents + tax_cents
            if tax_cents > MAX_CENTS or total_cents > MAX_CENTS:
                raise ValidationError(
                    "sale total exceeds the maximum amount")
            if parsed_payment is not None and parsed_payment[0] > total_cents:
                raise ConflictError(
                    "payment amount exceeds the sale total")

            sale_id = self._insert(
                "INSERT INTO sales (customer_id, prescription_id, sale_date,"
                " status, subtotal_cents, tax_cents, total_cents, notes)"
                " VALUES (?, ?, ?, 'completed', ?, ?, ?, ?)",
                (customer_id, prescription_id, sale_date, subtotal_cents,
                 tax_cents, total_cents, notes),
            )
            movement_type = "dispense" if prescription_id else "sale"
            for product, quantity, allocation in lines:
                rx_item = prescription_items.get(product["id"])
                rx_cycle = (rx_item.get("refill_cycle", 0)
                            if rx_item is not None else None)
                for batch, take in allocation:
                    self._execute(
                        "UPDATE batches SET quantity_on_hand ="
                        " quantity_on_hand - ? WHERE id = ?",
                        (take, batch["id"]))
                    self._insert(
                        "INSERT INTO sale_items (sale_id, product_id,"
                        " batch_id, quantity, unit_price_cents,"
                        " line_total_cents, rx_cycle)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (sale_id, product["id"], batch["id"], take,
                         product["price_cents"],
                         product["price_cents"] * take, rx_cycle),
                    )
                    self._movement(product["id"], batch["id"], movement_type,
                                   -take, "", "sale", sale_id, sale_date)
                rx_item = prescription_items.get(product["id"])
                if rx_item is not None:
                    self._execute(
                        "UPDATE prescription_items SET quantity_dispensed ="
                        " quantity_dispensed + ? WHERE id = ?",
                        (quantity, rx_item["id"]))
            if prescription_id is not None:
                self._recompute_prescription_status(prescription_id)
            if parsed_payment is not None:
                amount_cents, method, reference = parsed_payment
                self._insert(
                    "INSERT INTO payments (sale_id, amount_cents, method,"
                    " paid_date, reference) VALUES (?, ?, ?, ?, ?)",
                    (sale_id, amount_cents, method, sale_date, reference),
                )
            return self.get_sale(sale_id)

    def _paid_cents(self, sale_id):
        row = self._one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM payments"
            " WHERE sale_id = ? AND voided = 0",
            (sale_id,))
        return int(row["total"])

    def get_sale(self, sale_id):
        sale_id = self._id(sale_id, "sale_id")
        sale = self._require("sales", sale_id, "sale")
        sale["items"] = self._all(
            "SELECT si.*, p.sku AS product_sku, p.name AS product_name,"
            " b.lot AS batch_lot, b.expiry_date AS batch_expiry_date"
            " FROM sale_items si"
            " JOIN products p ON p.id = si.product_id"
            " JOIN batches b ON b.id = si.batch_id"
            " WHERE si.sale_id = ? ORDER BY si.id",
            (sale_id,),
        )
        sale["payments"] = self._all(
            "SELECT * FROM payments WHERE sale_id = ? ORDER BY id",
            (sale_id,))
        paid = self._paid_cents(sale_id)
        sale["paid_cents"] = paid
        sale["balance_cents"] = (-paid if sale["status"] == "voided"
                                 else sale["total_cents"] - paid)
        return sale

    def list_sales(self, status=None, from_date=None, to_date=None):
        clauses = []
        params = []
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, SALE_STATUSES, "status"))
        if from_date is not None:
            clauses.append("sale_date >= ?")
            params.append(validate_date(from_date, "from_date"))
        if to_date is not None:
            clauses.append("sale_date <= ?")
            params.append(validate_date(to_date, "to_date"))
        if from_date is not None and to_date is not None \
                and from_date > to_date:
            raise ValidationError("from_date must not be after to_date")
        sql = "SELECT * FROM sales"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY sale_date DESC, id DESC"
        sales = self._all(sql, params)
        for sale in sales:
            paid = self._paid_cents(sale["id"])
            sale["paid_cents"] = paid
            sale["balance_cents"] = (-paid if sale["status"] == "voided"
                                     else sale["total_cents"] - paid)
        return sales

    def add_payment(self, sale_id, amount, method="cash", paid_date=None,
                    reference=""):
        sale_id = self._id(sale_id, "sale_id")
        amount_cents = parse_money_to_cents(amount)
        if amount_cents <= 0:
            raise ValidationError("payment amount must be greater than zero")
        method = validate_choice(method, PAYMENT_METHODS, "method")
        paid_date = self._operational_date(paid_date, "paid_date")
        reference = validate_text(reference, "reference", required=False,
                                  max_len=200)
        with self.store.transaction():
            sale = self._require("sales", sale_id, "sale")
            if sale["status"] != "completed":
                raise ConflictError(
                    "payments can only be added to a completed sale"
                    " (sale is %s)" % sale["status"])
            if self._paid_cents(sale_id) + amount_cents > sale["total_cents"]:
                raise ConflictError(
                    "payment would exceed the sale total")
            payment_id = self._insert(
                "INSERT INTO payments (sale_id, amount_cents, method,"
                " paid_date, reference) VALUES (?, ?, ?, ?, ?)",
                (sale_id, amount_cents, method, paid_date, reference),
            )
            return self._require("payments", payment_id, "payment")

    def void_payment(self, payment_id):
        payment_id = self._id(payment_id, "payment_id")
        with self.store.transaction():
            payment = self._require("payments", payment_id, "payment")
            if payment["voided"]:
                raise ConflictError("payment is already voided")
            self._execute("UPDATE payments SET voided = 1 WHERE id = ?",
                          (payment_id,))
            return self._require("payments", payment_id, "payment")

    def sale_balance_cents(self, sale_id):
        """Balance owed on a sale, in cents.

        For a completed sale this is ``total - non-voided payments``.
        For a voided sale the total is no longer owed, so the balance is
        ``-(non-voided payments)``: a negative balance means a refund is
        owed to the customer.
        """
        sale_id = self._id(sale_id, "sale_id")
        sale = self._require("sales", sale_id, "sale")
        paid = self._paid_cents(sale_id)
        if sale["status"] == "voided":
            return -paid
        return sale["total_cents"] - paid

    def void_sale(self, sale_id, reason="", return_to_stock=True):
        """Void a completed sale.

        Batch quantities are restored only when the batch is still active
        and not expired today; otherwise the quantity is written off with
        an ``adjustment`` movement (delta 0, since the stock already left
        at sale time) recording the reason. Prescription dispensed
        quantities are decremented (floored at 0) only for items dispensed
        in the prescription item's current refill cycle: voiding a sale
        from before a refill does not restore quantity into the new cycle.
        The prescription status is then recomputed, unless it was
        cancelled or expired. Payments are kept, so any refund owed stays
        visible in the balance. A void that would return stock to a batch
        in a draft stock count is refused until the count completes.
        """
        sale_id = self._id(sale_id, "sale_id")
        reason = validate_text(reason, "reason", required=False, max_len=500)
        return_to_stock = validate_bool(return_to_stock, "return_to_stock")
        void_date = today_iso()
        with self.store.transaction():
            sale = self._require("sales", sale_id, "sale")
            if sale["status"] != "completed":
                raise ConflictError(
                    "only a completed sale can be voided (sale is %s)"
                    % sale["status"])
            self._execute(
                "UPDATE sales SET status = 'voided' WHERE id = ?", (sale_id,))
            items = self._all(
                "SELECT * FROM sale_items WHERE sale_id = ? ORDER BY id",
                (sale_id,))
            if return_to_stock:
                for item in items:
                    batch = self._require("batches", item["batch_id"],
                                          "batch")
                    if (batch["status"] == "active"
                            and batch["expiry_date"] >= void_date):
                        self._assert_batch_not_in_draft_count(batch["id"])
            per_product = {}
            cycle_by_product = {}
            for item in items:
                per_product[item["product_id"]] = (
                    per_product.get(item["product_id"], 0) + item["quantity"])
                cycle_by_product[item["product_id"]] = item.get("rx_cycle")
                batch = self._require("batches", item["batch_id"], "batch")
                restorable = (
                    return_to_stock
                    and batch["status"] == "active"
                    and batch["expiry_date"] >= void_date
                )
                if restorable:
                    self._execute(
                        "UPDATE batches SET quantity_on_hand ="
                        " quantity_on_hand + ? WHERE id = ?",
                        (item["quantity"], batch["id"]))
                    self._movement(item["product_id"], batch["id"], "return",
                                   item["quantity"], reason, "sale", sale_id,
                                   void_date)
                else:
                    if not return_to_stock:
                        write_off = reason or "voided sale, not returned"
                    elif batch["status"] != "active":
                        write_off = reason or (
                            "voided sale, batch %s, written off"
                            % batch["status"])
                    else:
                        write_off = reason or (
                            "voided sale, batch expired, written off")
                    self._movement(item["product_id"], batch["id"],
                                   "adjustment", 0, write_off, "sale",
                                   sale_id, void_date)
            if sale["prescription_id"] is not None:
                for product_id, quantity in per_product.items():
                    rx_item = self._one(
                        "SELECT * FROM prescription_items"
                        " WHERE prescription_id = ? AND product_id = ?",
                        (sale["prescription_id"], product_id))
                    if rx_item is None:
                        continue
                    # Legacy sales have no cycle snapshot; they belong
                    # to cycle 0, so they only restore quantity while
                    # the item is still in its first cycle.
                    sale_cycle = cycle_by_product.get(product_id)
                    if sale_cycle is None:
                        sale_cycle = 0
                    if sale_cycle != rx_item.get("refill_cycle", 0):
                        continue
                    self._execute(
                        "UPDATE prescription_items SET quantity_dispensed ="
                        " MAX(0, quantity_dispensed - ?)"
                        " WHERE id = ?",
                        (quantity, rx_item["id"]))
                self._recompute_prescription_status(sale["prescription_id"])
            return self.get_sale(sale_id)

    # ------------------------------------------------------------------
    # Purchase orders
    # ------------------------------------------------------------------
    def create_po(self, supplier_id, items, order_date=None, expected_date="",
                  notes=""):
        supplier_id = self._id(supplier_id, "supplier_id")
        order_date = self._date_or_today(order_date, "order_date")
        expected_date = self._optional_date(expected_date, "expected_date")
        if expected_date and expected_date < order_date:
            raise ValidationError(
                "expected_date must not be before order_date")
        notes = validate_text(notes, "notes", required=False, max_len=2000)
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError("a purchase order needs at least one item")
        parsed = {}
        order = []
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("purchase order items must be dicts")
            product_id = self._id(item.get("product_id"), "product_id")
            quantity = self._qty(item.get("quantity"))
            if "unit_cost" in item and item["unit_cost"] is not None:
                unit_cost_cents = parse_money_to_cents(item["unit_cost"])
            elif "unit_cost_cents" in item:
                unit_cost_cents = validate_int(
                    item["unit_cost_cents"], "unit_cost_cents", minimum=0,
                    maximum=10 ** 12)
            else:
                unit_cost_cents = None  # filled from the product below
            if product_id in parsed:
                existing_qty, existing_cost = parsed[product_id]
                if existing_cost != unit_cost_cents:
                    raise ValidationError(
                        "duplicate product %s with different unit costs"
                        % product_id)
                parsed[product_id] = (existing_qty + quantity, existing_cost)
            else:
                parsed[product_id] = (quantity, unit_cost_cents)
                order.append(product_id)
        with self.store.transaction():
            supplier = self._require("suppliers", supplier_id, "supplier")
            if not supplier["active"]:
                raise ConflictError(
                    "supplier %s is inactive" % supplier["name"])
            lines = []
            total_cents = 0
            for product_id in order:
                product = self._require("products", product_id, "product")
                quantity, unit_cost_cents = parsed[product_id]
                if unit_cost_cents is None:
                    unit_cost_cents = product["cost_cents"]
                line_total = quantity * unit_cost_cents
                if line_total > MAX_CENTS:
                    raise ValidationError(
                        "purchase order line total exceeds the maximum"
                        " amount")
                total_cents += line_total
                if total_cents > MAX_CENTS:
                    raise ValidationError(
                        "purchase order total exceeds the maximum amount")
                lines.append((product_id, quantity, unit_cost_cents))
            po_id = self._insert(
                "INSERT INTO purchase_orders (supplier_id, order_date,"
                " expected_date, status, total_cents, notes)"
                " VALUES (?, ?, ?, 'draft', ?, ?)",
                (supplier_id, order_date, expected_date, total_cents, notes),
            )
            for product_id, quantity, unit_cost_cents in lines:
                self._insert(
                    "INSERT INTO po_items (po_id, product_id,"
                    " quantity_ordered, unit_cost_cents) VALUES (?, ?, ?, ?)",
                    (po_id, product_id, quantity, unit_cost_cents),
                )
            return self.get_po(po_id)

    def get_po(self, po_id):
        po_id = self._id(po_id, "po_id")
        po = self._require("purchase_orders", po_id, "purchase order")
        po["items"] = self._all(
            "SELECT poi.*, p.sku AS product_sku, p.name AS product_name"
            " FROM po_items poi JOIN products p ON p.id = poi.product_id"
            " WHERE poi.po_id = ? ORDER BY poi.id",
            (po_id,),
        )
        return po

    def list_pos(self, status=None):
        sql = "SELECT * FROM purchase_orders"
        params = []
        if status is not None:
            sql += " WHERE status = ?"
            params.append(validate_choice(status, PO_STATUSES, "status"))
        sql += " ORDER BY order_date DESC, id DESC"
        return self._all(sql, params)

    def order_po(self, po_id):
        po_id = self._id(po_id, "po_id")
        with self.store.transaction():
            po = self._require("purchase_orders", po_id, "purchase order")
            if po["status"] != "draft":
                raise ConflictError(
                    "only a draft purchase order can be ordered (it is %s)"
                    % po["status"])
            self._execute(
                "UPDATE purchase_orders SET status = 'ordered' WHERE id = ?",
                (po_id,))
            return self.get_po(po_id)

    def cancel_po(self, po_id):
        po_id = self._id(po_id, "po_id")
        with self.store.transaction():
            po = self._require("purchase_orders", po_id, "purchase order")
            if po["status"] not in ("draft", "ordered"):
                raise ConflictError(
                    "a %s purchase order cannot be cancelled" % po["status"])
            row = self._one(
                "SELECT COALESCE(SUM(quantity_received), 0) AS total"
                " FROM po_items WHERE po_id = ?",
                (po_id,))
            if int(row["total"]) != 0:
                raise ConflictError(
                    "a purchase order with received items cannot be"
                    " cancelled")
            self._execute(
                "UPDATE purchase_orders SET status = 'cancelled' WHERE id = ?",
                (po_id,))
            return self.get_po(po_id)

    def receive_po_item(self, po_id, product_id, quantity, lot, expiry_date,
                        received_date=None):
        po_id = self._id(po_id, "po_id")
        product_id = self._id(product_id, "product_id")
        quantity = self._qty(quantity)
        lot = validate_text(lot, "lot", max_len=100)
        expiry_date = validate_date(expiry_date, "expiry_date")
        received_date = self._date_or_today(received_date, "received_date")
        if expiry_date < received_date:
            raise ValidationError(
                "expiry_date must not be before received_date")
        with self.store.transaction():
            po = self._require("purchase_orders", po_id, "purchase order")
            if po["status"] not in ("ordered", "partially_received"):
                raise ConflictError(
                    "items can only be received on an ordered purchase order"
                    " (it is %s)" % po["status"])
            item = self._one(
                "SELECT * FROM po_items WHERE po_id = ? AND product_id = ?",
                (po_id, product_id))
            if item is None:
                raise NotFoundError(
                    "product %s is not on purchase order %s"
                    % (product_id, po_id))
            remaining = item["quantity_ordered"] - item["quantity_received"]
            if quantity > remaining:
                raise ConflictError(
                    "receiving %d exceeds the remaining ordered quantity"
                    " (%d)" % (quantity, remaining))
            product = self._require("products", product_id, "product")
            batch = self._receive_batch(
                product, lot, expiry_date, quantity, po["supplier_id"],
                item["unit_cost_cents"], received_date)
            self._execute(
                "UPDATE po_items SET quantity_received ="
                " quantity_received + ? WHERE id = ?",
                (quantity, item["id"]))
            items = self._all(
                "SELECT * FROM po_items WHERE po_id = ?", (po_id,))
            status = ("received" if all(
                row["quantity_received"] >= row["quantity_ordered"]
                for row in items) else "partially_received")
            self._execute(
                "UPDATE purchase_orders SET status = ? WHERE id = ?",
                (status, po_id))
            result = self.get_po(po_id)
            result["received_batch_id"] = batch["id"]
            return result

    # ------------------------------------------------------------------
    # Recalls
    # ------------------------------------------------------------------
    def create_recall(self, batch_id, reason, announced_date=None):
        batch_id = self._id(batch_id, "batch_id")
        reason = validate_text(reason, "reason", max_len=500)
        announced_date = self._date_or_today(announced_date, "announced_date")
        with self.store.transaction():
            batch = self._require("batches", batch_id, "batch")
            open_recall = self._one(
                "SELECT id FROM recalls WHERE batch_id = ?"
                " AND status = 'open'",
                (batch_id,))
            if open_recall is not None:
                raise ConflictError(
                    "batch %s already has an open recall" % batch_id)
            if batch["status"] not in ("active", "quarantined"):
                raise ConflictError(
                    "a %s batch cannot be recalled" % batch["status"])
            recall_id = self._insert(
                "INSERT INTO recalls (batch_id, reason, announced_date,"
                " status, affected_quantity) VALUES (?, ?, ?, 'open', ?)",
                (batch_id, reason, announced_date, batch["quantity_on_hand"]),
            )
            self._execute(
                "UPDATE batches SET status = 'recalled' WHERE id = ?",
                (batch_id,))
            self._movement(batch["product_id"], batch_id, "recall", 0, reason,
                           "recall", recall_id, announced_date)
            return self._require("recalls", recall_id, "recall")

    def close_recall(self, recall_id, closed_date=None):
        recall_id = self._id(recall_id, "recall_id")
        closed_date = self._date_or_today(closed_date, "closed_date")
        with self.store.transaction():
            recall = self._require("recalls", recall_id, "recall")
            if recall["status"] != "open":
                raise ConflictError("recall is already closed")
            if closed_date < recall["announced_date"]:
                raise ValidationError(
                    "closed_date must not be before announced_date")
            self._execute(
                "UPDATE recalls SET status = 'closed', closed_date = ?"
                " WHERE id = ?",
                (closed_date, recall_id))
            # The batch stays recalled forever; closing the recall only
            # closes the paperwork.
            return self._require("recalls", recall_id, "recall")

    def list_recalls(self, status=None):
        sql = "SELECT * FROM recalls"
        params = []
        if status is not None:
            sql += " WHERE status = ?"
            params.append(validate_choice(status, RECALL_STATUSES, "status"))
        sql += " ORDER BY announced_date DESC, id DESC"
        return self._all(sql, params)

    # ------------------------------------------------------------------
    # Stock counts
    # ------------------------------------------------------------------
    def start_count(self, count_date=None, notes=""):
        count_date = self._date_or_today(count_date, "count_date")
        notes = validate_text(notes, "notes", required=False, max_len=2000)
        with self.store.transaction():
            draft = self._one(
                "SELECT id FROM stock_counts WHERE status = 'draft'")
            if draft is not None:
                raise ConflictError(
                    "a draft stock count already exists (id %s)"
                    % draft["id"])
            count_id = self._insert(
                "INSERT INTO stock_counts (count_date, status, notes)"
                " VALUES (?, 'draft', ?)",
                (count_date, notes),
            )
            batches = self._all(
                "SELECT * FROM batches WHERE quantity_on_hand > 0"
                " OR status = 'active' ORDER BY expiry_date, id")
            for batch in batches:
                expected = batch["quantity_on_hand"]
                self._insert(
                    "INSERT INTO count_items (count_id, batch_id,"
                    " expected_quantity, counted_quantity, variance)"
                    " VALUES (?, ?, ?, ?, 0)",
                    (count_id, batch["id"], expected, expected),
                )
            return self.get_count(count_id)

    def record_count(self, count_id, batch_id, counted_quantity):
        count_id = self._id(count_id, "count_id")
        batch_id = self._id(batch_id, "batch_id")
        counted_quantity = self._qty(counted_quantity, "counted_quantity",
                                     minimum=0)
        with self.store.transaction():
            count = self._require("stock_counts", count_id, "stock count")
            if count["status"] != "draft":
                raise ConflictError(
                    "counts can only be recorded on a draft stock count")
            item = self._one(
                "SELECT * FROM count_items WHERE count_id = ?"
                " AND batch_id = ?",
                (count_id, batch_id))
            if item is None:
                raise NotFoundError(
                    "batch %s is not part of stock count %s"
                    % (batch_id, count_id))
            if counted_quantity > item["expected_quantity"]:
                batch = self._require("batches", batch_id, "batch")
                if batch["status"] != "active":
                    raise ConflictError(
                        "cannot count extra stock into %s batch %s"
                        % (batch["status"], batch_id))
            self._execute(
                "UPDATE count_items SET counted_quantity = ?,"
                " variance = ? - expected_quantity WHERE id = ?",
                (counted_quantity, counted_quantity, item["id"]))
            return self._one(
                "SELECT * FROM count_items WHERE id = ?", (item["id"],))

    def complete_count(self, count_id):
        """Apply counted variances to batches and close the count.

        Each batch's on-hand moves by its variance (counted - expected),
        clamped so it never goes below zero; a ``count`` movement records
        the actual change for every nonzero variance. Items never recorded
        keep counted = expected, i.e. variance 0.
        """
        count_id = self._id(count_id, "count_id")
        with self.store.transaction():
            count = self._require("stock_counts", count_id, "stock count")
            if count["status"] != "draft":
                raise ConflictError("stock count is already completed")
            items = self._all(
                "SELECT * FROM count_items WHERE count_id = ? ORDER BY id",
                (count_id,))
            for item in items:
                variance = item["variance"]
                if variance == 0:
                    continue
                batch = self._require("batches", item["batch_id"], "batch")
                if variance > 0 and batch["status"] != "active":
                    raise ConflictError(
                        "cannot count extra stock into %s batch %s;"
                        " re-record the count for that batch first"
                        % (batch["status"], batch["id"]))
                new_on_hand = max(0, batch["quantity_on_hand"] + variance)
                actual_delta = new_on_hand - batch["quantity_on_hand"]
                # Keep on_hand <= quantity_received invariant (CSV import
                # enforces it) when a count finds extra stock.
                self._execute(
                    "UPDATE batches SET quantity_on_hand = ?,"
                    " quantity_received = MAX(quantity_received, ?)"
                    " WHERE id = ?",
                    (new_on_hand, new_on_hand, batch["id"]))
                self._movement(batch["product_id"], batch["id"], "count",
                               actual_delta, "stock count %s" % count_id,
                               "stock_count", count_id, count["count_date"])
            self._execute(
                "UPDATE stock_counts SET status = 'completed' WHERE id = ?",
                (count_id,))
            return self.get_count(count_id)

    def get_count(self, count_id):
        count_id = self._id(count_id, "count_id")
        count = self._require("stock_counts", count_id, "stock count")
        count["items"] = self._all(
            "SELECT ci.*, b.product_id AS product_id, b.lot AS batch_lot,"
            " b.expiry_date AS batch_expiry_date, b.status AS batch_status,"
            " p.sku AS product_sku, p.name AS product_name"
            " FROM count_items ci"
            " JOIN batches b ON b.id = ci.batch_id"
            " JOIN products p ON p.id = b.product_id"
            " WHERE ci.count_id = ? ORDER BY ci.id",
            (count_id,),
        )
        return count

    # ------------------------------------------------------------------
    # Adjustments
    # ------------------------------------------------------------------
    def adjust_stock(self, batch_id, delta, reason, movement_date=None):
        batch_id = self._id(batch_id, "batch_id")
        delta = validate_int(delta, "delta", minimum=-_MAX_QTY,
                             maximum=_MAX_QTY)
        if delta == 0:
            raise ValidationError("delta must not be zero")
        reason = validate_text(reason, "reason", max_len=500)
        movement_date = self._date_or_today(movement_date, "movement_date")
        with self.store.transaction():
            batch = self._require("batches", batch_id, "batch")
            self._assert_batch_not_in_draft_count(batch_id)
            if delta > 0 and batch["status"] != "active":
                raise ConflictError(
                    "cannot add stock to %s batch %s"
                    % (batch["status"], batch_id))
            if batch["quantity_on_hand"] + delta < 0:
                raise ConflictError(
                    "adjustment would take batch %s below zero" % batch_id)
            self._execute(
                "UPDATE batches SET quantity_on_hand = quantity_on_hand + ?,"
                " quantity_received = MAX(quantity_received,"
                " quantity_on_hand + ?) WHERE id = ?",
                (delta, delta, batch_id))
            self._movement(batch["product_id"], batch_id, "adjustment",
                           delta, reason, "batch", batch_id, movement_date)
            return self._require("batches", batch_id, "batch")

    # ------------------------------------------------------------------
    # Demo seed (fictional data only, dates relative to today)
    # ------------------------------------------------------------------
    def seed_demo(self):
        today = today_iso()
        with self.store.transaction():
            existing = self._one("SELECT COUNT(*) AS n FROM products")
            if int(existing["n"]) > 0:
                raise ConflictError(
                    "demo data can only be seeded into an empty database")
            self.update_settings(pharmacy_name="Demo Pharmacy",
                                 currency="USD", tax_bp=500,
                                 expiry_warn_days=90)
            supplier_a = self.add_supplier(
                "DemoMed Supplies", email="orders@demomed.example",
                phone="555-0100", lead_days=3,
                notes="Fictional demo supplier.")
            supplier_b = self.add_supplier(
                "SampleCare Wholesale", email="hello@samplecare.example",
                phone="555-0101", lead_days=5,
                notes="Fictional demo supplier.")

            catalogue = [
                # sku, name, price, category, manufacturer, cost, taxable,
                # requires_rx, controlled, reorder_point
                ("PARA-500", "Paracetamol 500mg", "6.50", "otc",
                 "DemoPharma", "3.00", True, False, False, 20),
                ("AMOX-250", "Amoxicillin 250mg", "12.00", "prescription",
                 "DemoPharma", "6.00", True, True, False, 10),
                ("CODE-30", "Codeine 30mg", "18.00", "controlled",
                 "DemoPharma", "9.00", True, True, True, 5),
                ("VITD-1000", "Vitamin D 1000IU", "14.99", "vitamin",
                 "SampleCare", "7.00", False, False, False, 10),
                ("IBUP-200", "Ibuprofen 200mg", "7.25", "otc",
                 "DemoPharma", "3.50", True, False, False, 15),
                ("CET-10", "Cetirizine 10mg", "8.40", "otc",
                 "SampleCare", "4.00", True, False, False, 10),
                ("BAND-01", "Adhesive Bandages", "4.20", "personal_care",
                 "SampleCare", "2.00", True, False, False, 10),
                ("THERM-01", "Digital Thermometer", "19.99", "device",
                 "SampleCare", "11.00", True, False, False, 3),
            ]
            products = {}
            for (sku, name, price, category, manufacturer, cost, taxable,
                 requires_rx, controlled, reorder) in catalogue:
                products[sku] = self.add_product(
                    sku, name, price, category=category,
                    manufacturer=manufacturer, cost=cost, taxable=taxable,
                    requires_prescription=requires_rx, controlled=controlled,
                    reorder_point=reorder)

            batch_count = 0

            def receive(sku, lot, expiry_offset, quantity, supplier,
                        received_offset):
                nonlocal batch_count
                self.receive_batch(
                    products[sku]["id"], lot,
                    add_days(today, expiry_offset), quantity,
                    supplier_id=supplier["id"],
                    received_date=add_days(today, received_offset))
                batch_count += 1

            # One batch expiring soon and one already expired, so the
            # expiry reporting has something to show on any run date.
            receive("PARA-500", "DEMO-P1", 30, 50, supplier_a, -60)
            receive("PARA-500", "DEMO-P2", 365, 100, supplier_a, -10)
            receive("AMOX-250", "DEMO-A1", 540, 60, supplier_a, -10)
            receive("CODE-30", "DEMO-C1", 365, 20, supplier_a, -10)
            receive("VITD-1000", "DEMO-V1", 720, 40, supplier_b, -10)
            receive("IBUP-200", "DEMO-I-OLD", -10, 20, supplier_a, -400)
            receive("IBUP-200", "DEMO-I1", 365, 40, supplier_a, -10)
            receive("CET-10", "DEMO-CT1", 540, 40, supplier_b, -10)
            receive("BAND-01", "DEMO-B1", 720, 80, supplier_b, -10)
            receive("THERM-01", "DEMO-T1", 1080, 10, supplier_b, -10)

            customer_one = self.add_customer(
                "Demo Customer One", email="one@demo.example",
                phone="555-0110", allergies="Penicillin",
                notes="Fictional demo customer.")
            customer_two = self.add_customer(
                "Demo Customer Two", email="two@demo.example",
                phone="555-0111", notes="Fictional demo customer.")
            self.add_customer(
                "Demo Customer Three", email="three@demo.example",
                phone="555-0112", allergies="Ibuprofen",
                notes="Fictional demo customer.")

            prescription = self.create_prescription(
                customer_one["id"], "Dr Demo Example",
                add_days(today, -7), add_days(today, 83),
                [{"product_id": products["AMOX-250"]["id"], "quantity": 21,
                  "dosage_instructions": "One capsule three times daily",
                  "refills_allowed": 1}],
                notes="Fictional demo prescription.")

            sale = self.create_sale(
                [{"product_id": products["AMOX-250"]["id"], "quantity": 21},
                 {"product_id": products["PARA-500"]["id"], "quantity": 2}],
                customer_id=customer_one["id"],
                prescription_id=prescription["id"],
                sale_date=today, notes="Fictional demo sale.")
            self.add_payment(sale["id"], format_cents(sale["total_cents"]),
                             method="card", paid_date=today,
                             reference="DEMO-PAY-1")

            po = self.create_po(
                supplier_a["id"],
                [{"product_id": products["PARA-500"]["id"], "quantity": 100,
                  "unit_cost": "3.00"},
                 {"product_id": products["CET-10"]["id"], "quantity": 50,
                  "unit_cost": "4.00"}],
                order_date=today, expected_date=add_days(today, 3),
                notes="Fictional demo purchase order.")
            self.order_po(po["id"])

            return {
                "suppliers": 2,
                "products": len(products),
                "batches": batch_count,
                "customers": 3,
                "prescription_id": prescription["id"],
                "sale_id": sale["id"],
                "po_id": po["id"],
                "customer_id": customer_two["id"],
            }
