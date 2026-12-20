"""Service layer for PetDesk Pro: all business rules live here.

Every mutating operation validates inputs, then repeats stock /
overlap / balance checks inside a BEGIN IMMEDIATE transaction.
Prices are gross cents; invoices split net + exact 18% VAT.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store

DEFAULT_SETTINGS = {
    "business_name": "PetDesk Pro",
    "rabies_policy": "block",          # block | warn
    "vaccination_warn_days": "30",
    "deposit_threshold_cents": str(d.DEFAULT_DEPOSIT_THRESHOLD_CENTS),
    "deposit_percent": str(d.DEFAULT_DEPOSIT_PERCENT),
    "require_shift": "0",
    "reminder_days": "3",
}


def _row(conn, table, row_id, label=None):
    row = conn.execute(f"SELECT * FROM {table} WHERE id=?",
                       (row_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"{label or table[:-1]} {row_id} not found.")
    return dict(row)


class PetService:
    def __init__(self, store=None):
        self.store = store or Store(":memory:")

    # ---------- settings ----------
    def get_setting(self, key):
        row = self.store.query_one(
            "SELECT value FROM settings WHERE key=?", (key,))
        if row:
            return row["value"]
        if key in DEFAULT_SETTINGS:
            return DEFAULT_SETTINGS[key]
        raise NotFoundError(f"Unknown setting: {key}")

    @staticmethod
    def _validate_setting_value(key, value):
        """Validate one setting (also used for snapshot restore)."""
        if key not in DEFAULT_SETTINGS:
            raise ValidationError(f"Unknown setting: {key}")
        if not isinstance(value, str):
            raise ValidationError(f"Setting {key} must be text.")
        value = d.validate_text(value, key, required=True, max_length=200)
        if key == "rabies_policy":
            d.validate_choice(value, key, d.RABIES_POLICIES)
        elif key in ("vaccination_warn_days", "reminder_days"):
            d.validate_int(int(value) if value.isdigit() else -1, key,
                           minimum=0, maximum=365)
        elif key == "deposit_threshold_cents":
            d.validate_cents(int(value) if value.isdigit() else -1, key)
        elif key == "deposit_percent":
            d.validate_int(int(value) if value.isdigit() else -1, key,
                           minimum=0, maximum=100)
        elif key == "require_shift":
            if value not in ("0", "1"):
                raise ValidationError("require_shift must be 0 or 1.")
        return value

    def set_setting(self, key, value):
        value = self._validate_setting_value(key, str(value))
        self.store.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        return {key: value}

    def settings(self):
        return {k: self.get_setting(k) for k in DEFAULT_SETTINGS}

    def _int_setting(self, key):
        return int(self.get_setting(key))

    # ---------- generic helpers ----------
    def _get(self, table, row_id, label):
        d.validate_id(row_id, f"{label}_id")
        row = self.store.query_one(f"SELECT * FROM {table} WHERE id=?",
                                   (row_id,))
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found.")
        return row

    def _list(self, table, where="", params=(), order="id"):
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        sql += f" ORDER BY {order}"
        return self.store.query(sql, params)

    def _update(self, table, row_id, label, fields, allowed):
        current = self._get(table, row_id, label)
        unknown = set(fields) - set(allowed)
        if unknown:
            raise ValidationError(
                f"Unknown {label} fields: {', '.join(sorted(unknown))}")
        if not fields:
            return current
        sets = ",".join(f"{k}=?" for k in fields)
        self.store.execute(f"UPDATE {table} SET {sets} WHERE id=?",
                           (*fields.values(), row_id))
        return self._get(table, row_id, label)

    # ---------- suppliers / products ----------
    def add_supplier(self, name, contact_name="", phone="", email="",
                     lead_time_days=2, notes=""):
        values = (d.validate_name(name), d.validate_name(contact_name, "contact_name")
                  if contact_name else "", d.validate_phone(phone),
                  d.validate_email(email),
                  d.validate_int(lead_time_days, "lead_time_days",
                                 minimum=0, maximum=365),
                  d.validate_text(notes, "notes"))
        try:
            sid = self.store.execute(
                "INSERT INTO suppliers(name,contact_name,phone,email,"
                "lead_time_days,notes) VALUES(?,?,?,?,?,?)", values)
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"Supplier already exists: {name}") from None
            raise
        return self.get_supplier(sid)

    def get_supplier(self, supplier_id):
        return self._get("suppliers", supplier_id, "supplier")

    def list_suppliers(self, active_only=False):
        return self._list("suppliers", "active=1" if active_only else "",
                          order="name")

    def update_supplier(self, supplier_id, **fields):
        if "name" in fields:
            fields["name"] = d.validate_name(fields["name"])
        if "phone" in fields:
            fields["phone"] = d.validate_phone(fields["phone"])
        if "email" in fields:
            fields["email"] = d.validate_email(fields["email"])
        if "lead_time_days" in fields:
            fields["lead_time_days"] = d.validate_int(
                fields["lead_time_days"], "lead_time_days", minimum=0,
                maximum=365)
        if "active" in fields:
            fields["active"] = int(d.validate_bool(fields["active"], "active"))
        for key in ("contact_name", "notes"):
            if key in fields:
                fields[key] = d.validate_text(fields[key], key)
        return self._update("suppliers", supplier_id, "supplier", fields,
                            ("name", "contact_name", "phone", "email",
                             "lead_time_days", "notes", "active"))

    def add_product(self, name, sku="", category="other", brand="",
                    species="other", cost_cents=0, price_cents=0,
                    default_shelf_life_days=365, low_stock_qty=0,
                    supplier_id=None, notes=""):
        if supplier_id is not None:
            self.get_supplier(supplier_id)
        values = (d.validate_name(name), d.validate_sku(sku),
                  d.validate_choice(category, "category", d.PRODUCT_CATEGORIES),
                  d.validate_text(brand, "brand", max_length=200),
                  d.validate_choice(species, "species", d.SPECIES),
                  d.validate_cents(cost_cents, "cost_cents"),
                  d.validate_cents(price_cents, "price_cents"),
                  d.validate_int(default_shelf_life_days,
                                 "default_shelf_life_days", minimum=1,
                                 maximum=3650),
                  d.validate_int(low_stock_qty, "low_stock_qty", minimum=0,
                                 maximum=d.MAX_QUANTITY),
                  supplier_id, d.validate_text(notes, "notes"))
        try:
            pid = self.store.execute(
                "INSERT INTO products(name,sku,category,brand,species,"
                "cost_cents,price_cents,default_shelf_life_days,"
                "low_stock_qty,supplier_id,notes) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)", values)
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"SKU already exists: {sku}") from None
            raise
        return self.get_product(pid)

    def get_product(self, product_id):
        product = self._get("products", product_id, "product")
        product.update(self._stock_summary(product_id))
        product["margin_percent_x100"] = d.margin_percent_x100(
            product["cost_cents"], product["price_cents"])
        return product

    def list_products(self, active_only=False, category=None):
        where, params = [], []
        if active_only:
            where.append("active=1")
        if category:
            where.append("category=?")
            params.append(d.validate_choice(category, "category",
                                            d.PRODUCT_CATEGORIES))
        rows = self._list("products", " AND ".join(where), params,
                          order="name")
        for row in rows:
            row.update(self._stock_summary(row["id"]))
        return rows

    def update_product(self, product_id, **fields):
        validators = {
            "name": lambda v: d.validate_name(v),
            "sku": d.validate_sku,
            "category": lambda v: d.validate_choice(
                v, "category", d.PRODUCT_CATEGORIES),
            "species": lambda v: d.validate_choice(v, "species", d.SPECIES),
            "cost_cents": lambda v: d.validate_cents(v, "cost_cents"),
            "price_cents": lambda v: d.validate_cents(v, "price_cents"),
            "default_shelf_life_days": lambda v: d.validate_int(
                v, "default_shelf_life_days", minimum=1, maximum=3650),
            "low_stock_qty": lambda v: d.validate_int(
                v, "low_stock_qty", minimum=0, maximum=d.MAX_QUANTITY),
            "active": lambda v: int(d.validate_bool(v, "active")),
            "brand": lambda v: d.validate_text(v, "brand", max_length=200),
            "notes": lambda v: d.validate_text(v, "notes"),
        }
        for key, fn in validators.items():
            if key in fields:
                fields[key] = fn(fields[key])
        if fields.get("supplier_id") is not None:
            self.get_supplier(fields["supplier_id"])
        try:
            updated = self._update(
                "products", product_id, "product", fields,
                tuple(validators) + ("supplier_id",))
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError("SKU already exists.") from None
            raise
        return self.get_product(updated["id"])

    # ---------- inventory ----------
    def _stock_summary(self, product_id, on=None):
        on = (on or date.today()).isoformat()
        row = self.store.query_one(
            "SELECT COALESCE(SUM(qty_remaining),0) AS total, "
            "COALESCE(SUM(CASE WHEN expires_on>=? THEN qty_remaining "
            "ELSE 0 END),0) AS sellable, "
            "COALESCE(SUM(CASE WHEN expires_on<? THEN qty_remaining "
            "ELSE 0 END),0) AS expired, "
            "MIN(CASE WHEN qty_remaining>0 AND expires_on>=? "
            "THEN expires_on END) AS next_expiry "
            "FROM batches WHERE product_id=?", (on, on, on, product_id))
        return {"stock_qty": row["total"], "sellable_qty": row["sellable"],
                "expired_qty": row["expired"],
                "next_expiry": row["next_expiry"]}

    def _balance(self, conn, product_id):
        return conn.execute(
            "SELECT COALESCE(SUM(qty_remaining),0) FROM batches "
            "WHERE product_id=?", (product_id,)).fetchone()[0]

    def _movement(self, conn, product_id, batch_id, delta, kind,
                  reason="", ref_type="", ref_id=None):
        conn.execute(
            "INSERT INTO stock_movements(product_id,batch_id,delta_qty,"
            "balance_after_qty,kind,reason,ref_type,ref_id) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (product_id, batch_id, delta, self._balance(conn, product_id),
             kind, reason, ref_type, ref_id))

    def _insert_batch(self, conn, product, qty, received_on, expires_on,
                      unit_cost, supplier_id=None, po_id=None, lot_code="",
                      notes="", kind="receipt", ref_type="", ref_id=None):
        cur = conn.execute(
            "INSERT INTO batches(product_id,qty_received,qty_remaining,"
            "received_on,expires_on,unit_cost_cents,supplier_id,"
            "purchase_order_id,lot_code,notes) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (product["id"], qty, qty, received_on, expires_on, unit_cost,
             supplier_id, po_id, lot_code, notes))
        batch_id = cur.lastrowid
        self._movement(conn, product["id"], batch_id, qty, kind,
                       ref_type=ref_type, ref_id=ref_id)
        return batch_id

    def receive_batch(self, product_id, qty, received_on=None,
                      expires_on=None, unit_cost_cents=None,
                      supplier_id=None, lot_code="", notes=""):
        product = self.get_product(product_id)
        qty = d.validate_int(qty, "qty", minimum=1, maximum=d.MAX_QUANTITY)
        received = d.parse_date(received_on) if received_on else date.today()
        if expires_on:
            expires = d.parse_date(expires_on)
        else:
            expires = d.add_days(received, product["default_shelf_life_days"])
        if expires < received:
            raise ValidationError("expires_on is before received_on.")
        cost = product["cost_cents"] if unit_cost_cents is None else \
            d.validate_cents(unit_cost_cents, "unit_cost_cents")
        if supplier_id is not None:
            self.get_supplier(supplier_id)
        with self.store.transaction() as conn:
            batch_id = self._insert_batch(
                conn, product, qty, received.isoformat(),
                expires.isoformat(), cost, supplier_id,
                lot_code=d.validate_text(lot_code, "lot_code", max_length=100),
                notes=d.validate_text(notes, "notes"))
        return self._get("batches", batch_id, "batch")

    def list_batches(self, product_id=None, include_empty=False):
        where, params = [], []
        if product_id is not None:
            where.append("product_id=?")
            params.append(d.validate_id(product_id, "product_id"))
        if not include_empty:
            where.append("qty_remaining>0")
        return self._list("batches", " AND ".join(where), params,
                          order="expires_on, received_on, id")

    def _consume_fefo(self, conn, product_id, qty, on, kind, reason="",
                      ref_type="", ref_id=None, include_expired=False):
        """Consume earliest-expiry first; returns [(batch, taken), ...]."""
        sql = ("SELECT * FROM batches WHERE product_id=? AND qty_remaining>0")
        params = [product_id]
        if not include_expired:
            sql += " AND expires_on>=?"
            params.append(on.isoformat())
        sql += " ORDER BY expires_on, received_on, id"
        batches = [dict(r) for r in conn.execute(sql, params)]
        available = sum(b["qty_remaining"] for b in batches)
        if available < qty:
            expired = conn.execute(
                "SELECT COALESCE(SUM(qty_remaining),0) FROM batches "
                "WHERE product_id=? AND expires_on<?",
                (product_id, on.isoformat())).fetchone()[0]
            extra = f" ({expired} expired units cannot be sold)" \
                if expired and not include_expired else ""
            raise ConflictError(
                f"Insufficient stock for product {product_id}: "
                f"need {qty}, have {available}{extra}.")
        taken, remaining = [], qty
        for batch in batches:
            if remaining == 0:
                break
            take = min(remaining, batch["qty_remaining"])
            conn.execute("UPDATE batches SET qty_remaining=qty_remaining-? "
                         "WHERE id=?", (take, batch["id"]))
            self._movement(conn, product_id, batch["id"], -take, kind,
                           reason, ref_type, ref_id)
            taken.append((batch, take))
            remaining -= take
        return taken

    def record_waste(self, product_id, qty, reason="damaged", batch_id=None,
                     recorded_on=None, notes=""):
        self.get_product(product_id)
        qty = d.validate_int(qty, "qty", minimum=1, maximum=d.MAX_QUANTITY)
        reason = d.validate_choice(reason, "reason", d.WASTE_REASONS)
        on = d.parse_date(recorded_on) if recorded_on else date.today()
        with self.store.transaction() as conn:
            if batch_id is not None:
                batch = _row(conn, "batches", d.validate_id(batch_id, "batch_id"),
                             "batch")
                if batch["product_id"] != product_id:
                    raise ValidationError("Batch belongs to another product.")
                if batch["qty_remaining"] < qty:
                    raise ConflictError("Batch has less than the waste qty.")
                conn.execute(
                    "UPDATE batches SET qty_remaining=qty_remaining-? "
                    "WHERE id=?", (qty, batch_id))
                self._movement(conn, product_id, batch_id, -qty, "waste",
                               reason)
                allocations = [(batch, qty)]
            else:
                allocations = self._consume_fefo(
                    conn, product_id, qty, on, "waste", reason,
                    include_expired=True)
            waste_ids = []
            for batch, take in allocations:
                cur = conn.execute(
                    "INSERT INTO waste_records(product_id,batch_id,qty,"
                    "reason,cost_cents,recorded_on,notes) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (product_id, batch["id"], take, reason,
                     take * batch["unit_cost_cents"], on.isoformat(),
                     d.validate_text(notes, "notes")))
                waste_ids.append(cur.lastrowid)
        return [self._get("waste_records", wid, "waste record")
                for wid in waste_ids]

    def write_off_expired(self, on=None):
        on = d.parse_date(on) if on else date.today()
        rows = self.store.query(
            "SELECT * FROM batches WHERE qty_remaining>0 AND expires_on<? "
            "ORDER BY expires_on", (on.isoformat(),))
        written = []
        for batch in rows:
            written.extend(self.record_waste(
                batch["product_id"], batch["qty_remaining"], "expired",
                batch_id=batch["id"], recorded_on=on))
        return written

    def adjust_stock(self, product_id, delta, reason="", on=None):
        product = self.get_product(product_id)
        delta = d.validate_int(delta, "delta", minimum=-d.MAX_QUANTITY,
                               maximum=d.MAX_QUANTITY)
        if delta == 0:
            raise ValidationError("delta must not be zero.")
        on = d.parse_date(on) if on else date.today()
        with self.store.transaction() as conn:
            if delta > 0:
                self._insert_batch(
                    conn, product, delta, on.isoformat(),
                    d.add_days(on, product["default_shelf_life_days"])
                    .isoformat(), product["cost_cents"], kind="adjustment")
                # tag the movement reason
                conn.execute(
                    "UPDATE stock_movements SET reason=? WHERE id="
                    "(SELECT MAX(id) FROM stock_movements)",
                    (d.validate_text(reason, "reason"),))
            else:
                self._consume_fefo(conn, product_id, -delta, on,
                                   "adjustment",
                                   d.validate_text(reason, "reason"),
                                   include_expired=True)
        return self.get_product(product_id)

    def list_movements(self, product_id=None, limit=200):
        limit = d.validate_int(limit, "limit", minimum=1, maximum=10000)
        where, params = "", []
        if product_id is not None:
            where, params = "product_id=?", [d.validate_id(product_id)]
        rows = self._list("stock_movements", where, params, order="id DESC")
        return rows[:limit]

    def low_stock(self):
        return [p for p in self.list_products(active_only=True)
                if p["sellable_qty"] <= p["low_stock_qty"]]

    def expiring_batches(self, within_days=30, on=None):
        within = d.validate_int(within_days, "within_days", minimum=0,
                                maximum=3650)
        on = d.parse_date(on) if on else date.today()
        until = d.add_days(on, within).isoformat()
        return self.store.query(
            "SELECT b.*, p.name AS product_name FROM batches b "
            "JOIN products p ON p.id=b.product_id "
            "WHERE b.qty_remaining>0 AND b.expires_on>=? AND b.expires_on<=? "
            "ORDER BY b.expires_on", (on.isoformat(), until))

    def expired_batches(self, on=None):
        on = d.parse_date(on) if on else date.today()
        return self.store.query(
            "SELECT b.*, p.name AS product_name FROM batches b "
            "JOIN products p ON p.id=b.product_id "
            "WHERE b.qty_remaining>0 AND b.expires_on<? "
            "ORDER BY b.expires_on", (on.isoformat(),))

    # ---------- purchase orders ----------
    def create_purchase_order(self, supplier_id, lines, ordered_on=None,
                              expected_on=None, notes=""):
        supplier = self.get_supplier(supplier_id)
        if not supplier["active"]:
            raise ConflictError("Supplier is inactive.")
        if not lines:
            raise ValidationError("Purchase order needs at least one line.")
        ordered = d.parse_date(ordered_on) if ordered_on else date.today()
        expected = d.parse_date(expected_on) if expected_on else \
            d.add_days(ordered, supplier["lead_time_days"])
        if not isinstance(lines, (list, tuple)):
            raise ValidationError("Purchase order lines must be a list.")
        seen, parsed = set(), []
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError(
                    "Each purchase order line must be an object with "
                    "product_id and qty.")
            pid = d.validate_id(line.get("product_id"), "product_id")
            if pid in seen:
                raise ValidationError(f"Duplicate product {pid} in order.")
            seen.add(pid)
            product = self.get_product(pid)
            qty = d.validate_int(line.get("qty"), "qty", minimum=1,
                                 maximum=d.MAX_QUANTITY)
            cost = line.get("unit_cost_cents", product["cost_cents"])
            cost = d.validate_cents(cost, "unit_cost_cents")
            shelf = line.get("shelf_life_days")
            if shelf is not None:
                shelf = d.validate_int(shelf, "shelf_life_days", minimum=1,
                                       maximum=3650)
            if qty * cost > d.MAX_CENTS:
                raise ValidationError(
                    "Purchase order line total is unreasonably large.")
            parsed.append((pid, qty, cost, shelf))
        total = sum(q * c for _, q, c, _ in parsed)
        if total > d.MAX_CENTS:
            raise ValidationError(
                "Purchase order total is unreasonably large.")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO purchase_orders(supplier_id,status,ordered_on,"
                "expected_on,total_cost_cents,notes) "
                "VALUES(?,'draft',?,?,?,?)",
                (supplier_id, ordered.isoformat(), expected.isoformat(),
                 total, d.validate_text(notes, "notes")))
            po_id = cur.lastrowid
            for pid, qty, cost, shelf in parsed:
                conn.execute(
                    "INSERT INTO purchase_order_lines(purchase_order_id,"
                    "product_id,qty_ordered,unit_cost_cents,shelf_life_days) "
                    "VALUES(?,?,?,?,?)", (po_id, pid, qty, cost, shelf))
        return self.get_purchase_order(po_id)

    def get_purchase_order(self, po_id):
        po = self._get("purchase_orders", po_id, "purchase order")
        po["lines"] = self.store.query(
            "SELECT l.*, p.name AS product_name FROM purchase_order_lines l "
            "JOIN products p ON p.id=l.product_id "
            "WHERE l.purchase_order_id=? ORDER BY l.id", (po_id,))
        po["received_cost_cents"] = sum(
            l["qty_received"] * l["unit_cost_cents"] for l in po["lines"])
        return po

    def list_purchase_orders(self, status=None):
        where, params = "", []
        if status:
            where = "status=?"
            params = [d.validate_choice(status, "status", d.PO_STATUSES)]
        return [self.get_purchase_order(r["id"])
                for r in self._list("purchase_orders", where, params,
                                    order="id DESC")]

    def _po_transition(self, po_id, allowed, new_status):
        with self.store.transaction() as conn:
            po = _row(conn, "purchase_orders", d.validate_id(po_id), "purchase order")
            if po["status"] not in allowed:
                raise ConflictError(
                    f"Cannot move purchase order from {po['status']} "
                    f"to {new_status}.")
            conn.execute("UPDATE purchase_orders SET status=? WHERE id=?",
                         (new_status, po_id))
        return self.get_purchase_order(po_id)

    def order_purchase_order(self, po_id):
        return self._po_transition(po_id, ("draft",), "ordered")

    def cancel_purchase_order(self, po_id):
        return self._po_transition(
            po_id, ("draft", "ordered", "partially_received"), "cancelled")

    def receive_purchase_order(self, po_id, receipts, received_on=None):
        received = d.parse_date(received_on) if received_on else date.today()
        if not receipts:
            raise ValidationError("Nothing to receive.")
        with self.store.transaction() as conn:
            po = _row(conn, "purchase_orders", d.validate_id(po_id),
                      "purchase order")
            if po["status"] not in ("ordered", "partially_received"):
                raise ConflictError(
                    f"Cannot receive a purchase order in {po['status']} state.")
            for receipt in receipts:
                if not isinstance(receipt, dict):
                    raise ValidationError(
                        "Each receipt must be an object with product_id "
                        "and qty.")
                pid = d.validate_id(receipt.get("product_id"), "product_id")
                qty = d.validate_int(receipt.get("qty"), "qty", minimum=1,
                                     maximum=d.MAX_QUANTITY)
                line = conn.execute(
                    "SELECT * FROM purchase_order_lines WHERE "
                    "purchase_order_id=? AND product_id=?",
                    (po_id, pid)).fetchone()
                if line is None:
                    raise ValidationError(
                        f"Product {pid} is not on this purchase order.")
                line = dict(line)
                if line["qty_received"] + qty > line["qty_ordered"]:
                    raise ConflictError(
                        f"Receiving {qty} exceeds ordered remainder for "
                        f"product {pid}.")
                product = _row(conn, "products", pid, "product")
                shelf = line["shelf_life_days"] or \
                    product["default_shelf_life_days"]
                expires = receipt.get("expires_on")
                expires = d.parse_date(expires) if expires else \
                    d.add_days(received, shelf)
                if expires < received:
                    raise ValidationError("expires_on is before received_on.")
                self._insert_batch(
                    conn, product, qty, received.isoformat(),
                    expires.isoformat(), line["unit_cost_cents"],
                    supplier_id=po["supplier_id"], po_id=po_id,
                    lot_code=d.validate_text(receipt.get("lot_code", ""),
                                             "lot_code", max_length=100),
                    ref_type="purchase_order", ref_id=po_id)
                conn.execute(
                    "UPDATE purchase_order_lines SET "
                    "qty_received=qty_received+? WHERE id=?",
                    (qty, line["id"]))
            lines = [dict(r) for r in conn.execute(
                "SELECT * FROM purchase_order_lines WHERE "
                "purchase_order_id=?", (po_id,))]
            status = "received" if all(
                l["qty_received"] >= l["qty_ordered"] for l in lines) \
                else "partially_received"
            conn.execute("UPDATE purchase_orders SET status=? WHERE id=?",
                         (status, po_id))
        return self.get_purchase_order(po_id)

    # ---------- customers / pets / vaccinations ----------
    def add_customer(self, name, phone="", email="", address="",
                     discount_percent=0, credit_limit_cents=0,
                     payment_terms_days=0, notes=""):
        values = (d.validate_name(name), d.validate_phone(phone),
                  d.validate_email(email),
                  d.validate_text(address, "address", max_length=500),
                  d.validate_int(discount_percent, "discount_percent",
                                 minimum=0, maximum=100),
                  d.validate_cents(credit_limit_cents, "credit_limit_cents"),
                  d.validate_int(payment_terms_days, "payment_terms_days",
                                 minimum=0, maximum=365),
                  d.validate_text(notes, "notes"))
        cid = self.store.execute(
            "INSERT INTO customers(name,phone,email,address,"
            "discount_percent,credit_limit_cents,payment_terms_days,notes) "
            "VALUES(?,?,?,?,?,?,?,?)", values)
        return self.get_customer(cid)

    def get_customer(self, customer_id):
        customer = self._get("customers", customer_id, "customer")
        customer["open_balance_cents"] = self.customer_open_balance(customer_id)
        customer["pet_count"] = self.store.query_one(
            "SELECT COUNT(*) AS n FROM pets WHERE customer_id=? AND active=1",
            (customer_id,))["n"]
        return customer

    def list_customers(self, active_only=False, search=""):
        where, params = [], []
        if active_only:
            where.append("active=1")
        if search:
            where.append("(name LIKE ? OR phone LIKE ? OR email LIKE ?)")
            like = f"%{search}%"
            params += [like, like, like]
        return self._list("customers", " AND ".join(where), params,
                          order="name")

    def update_customer(self, customer_id, **fields):
        validators = {
            "name": lambda v: d.validate_name(v),
            "phone": d.validate_phone, "email": d.validate_email,
            "discount_percent": lambda v: d.validate_int(
                v, "discount_percent", minimum=0, maximum=100),
            "credit_limit_cents": lambda v: d.validate_cents(
                v, "credit_limit_cents"),
            "payment_terms_days": lambda v: d.validate_int(
                v, "payment_terms_days", minimum=0, maximum=365),
            "active": lambda v: int(d.validate_bool(v, "active")),
            "address": lambda v: d.validate_text(v, "address",
                                                 max_length=500),
            "notes": lambda v: d.validate_text(v, "notes"),
        }
        for key, fn in validators.items():
            if key in fields:
                fields[key] = fn(fields[key])
        updated = self._update("customers", customer_id, "customer", fields,
                               tuple(validators))
        return self.get_customer(updated["id"])

    def customer_open_balance(self, customer_id):
        row = self.store.query_one(
            "SELECT COALESCE(SUM(gross_cents-paid_cents),0) AS bal "
            "FROM invoices WHERE customer_id=? AND status='open'",
            (customer_id,))
        return row["bal"]

    def add_pet(self, customer_id, name, species="dog", breed="", sex="",
                birthdate=None, weight_grams=5000, temperament="unknown",
                allergies="", medical_notes="", handling_flags="",
                microchip=""):
        customer = self.get_customer(customer_id)
        if not customer["active"]:
            raise ConflictError("Customer is inactive.")
        sex = d.validate_text(sex, "sex", max_length=20)
        if sex and sex not in d.PET_SEXES:
            raise ValidationError(f"Invalid sex: {sex!r}.")
        born = None
        if birthdate:
            born = d.parse_date(birthdate)
            if born > date.today():
                raise ValidationError("birthdate is in the future.")
        weight = d.validate_int(weight_grams, "weight_grams", minimum=1,
                                maximum=d.MAX_WEIGHT_GRAMS)
        values = (customer_id, d.validate_name(name),
                  d.validate_choice(species, "species", d.SPECIES),
                  d.validate_text(breed, "breed", max_length=200), sex,
                  born.isoformat() if born else None, weight,
                  d.validate_choice(temperament, "temperament",
                                    d.TEMPERAMENTS),
                  d.validate_text(allergies, "allergies"),
                  d.validate_text(medical_notes, "medical_notes"),
                  d.validate_text(handling_flags, "handling_flags"),
                  d.validate_text(microchip, "microchip", max_length=64))
        pid = self.store.execute(
            "INSERT INTO pets(customer_id,name,species,breed,sex,birthdate,"
            "weight_grams,temperament,allergies,medical_notes,"
            "handling_flags,microchip) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            values)
        return self.get_pet(pid)

    def get_pet(self, pet_id, on=None):
        pet = self._get("pets", pet_id, "pet")
        pet["size_class"] = d.size_class_for_weight(pet["weight_grams"])
        if pet["birthdate"]:
            pet.update(d.pet_age(pet["birthdate"], on))
        else:
            pet.update({"age_days": None, "age_years": None,
                        "age_months": None})
        pet["vaccinations"] = self.list_vaccinations(pet_id)
        pet["rabies"] = self.vaccination_status(pet_id, "rabies", on=on)
        return pet

    def list_pets(self, customer_id=None, active_only=False, species=None):
        where, params = [], []
        if customer_id is not None:
            where.append("customer_id=?")
            params.append(d.validate_id(customer_id, "customer_id"))
        if active_only:
            where.append("active=1")
        if species:
            where.append("species=?")
            params.append(d.validate_choice(species, "species", d.SPECIES))
        rows = self._list("pets", " AND ".join(where), params, order="name")
        for row in rows:
            row["size_class"] = d.size_class_for_weight(row["weight_grams"])
        return rows

    def update_pet(self, pet_id, **fields):
        validators = {
            "name": lambda v: d.validate_name(v),
            "species": lambda v: d.validate_choice(v, "species", d.SPECIES),
            "weight_grams": lambda v: d.validate_int(
                v, "weight_grams", minimum=1, maximum=d.MAX_WEIGHT_GRAMS),
            "temperament": lambda v: d.validate_choice(
                v, "temperament", d.TEMPERAMENTS),
            "active": lambda v: int(d.validate_bool(v, "active")),
            "birthdate": lambda v: (d.parse_date(v).isoformat() if v
                                    else None),
            "breed": lambda v: d.validate_text(v, "breed", max_length=200),
            "allergies": lambda v: d.validate_text(v, "allergies"),
            "medical_notes": lambda v: d.validate_text(v, "medical_notes"),
            "handling_flags": lambda v: d.validate_text(v, "handling_flags"),
            "microchip": lambda v: d.validate_text(v, "microchip",
                                                   max_length=64),
        }
        if "sex" in fields:
            sex = d.validate_text(fields["sex"], "sex", max_length=20)
            if sex and sex not in d.PET_SEXES:
                raise ValidationError(
                    f"sex must be one of {', '.join(d.PET_SEXES)} or empty, "
                    f"got {fields['sex']!r}.")
            fields["sex"] = sex
        for key, fn in validators.items():
            if key in fields:
                fields[key] = fn(fields[key])
        if fields.get("birthdate") and \
                d.parse_date(fields["birthdate"]) > date.today():
            raise ValidationError("birthdate is in the future.")
        updated = self._update(
            "pets", pet_id, "pet", fields,
            tuple(validators) + ("sex",))
        return self.get_pet(updated["id"])

    def add_vaccination(self, pet_id, kind="rabies", expires_on=None,
                        given_on=None, vet_name="", notes=""):
        self._get("pets", pet_id, "pet")
        kind = d.validate_choice(kind, "kind", d.VACCINE_KINDS)
        if not expires_on:
            raise ValidationError("expires_on is required for a vaccination.")
        expires = d.parse_date(expires_on)
        given = d.parse_date(given_on) if given_on else None
        if given and given > expires:
            raise ValidationError("given_on is after expires_on.")
        vid = self.store.execute(
            "INSERT INTO vaccinations(pet_id,kind,given_on,expires_on,"
            "vet_name,notes) VALUES(?,?,?,?,?,?)",
            (pet_id, kind, given.isoformat() if given else None,
             expires.isoformat(),
             d.validate_text(vet_name, "vet_name", max_length=200),
             d.validate_text(notes, "notes")))
        return self._get("vaccinations", vid, "vaccination")

    def list_vaccinations(self, pet_id):
        return self._list("vaccinations", "pet_id=?",
                          [d.validate_id(pet_id, "pet_id")],
                          order="expires_on DESC")

    def vaccination_status(self, pet_id, kind="rabies", on=None):
        on = d.parse_date(on) if on else date.today()
        # A vaccination recorded with a future given_on has not happened
        # yet on `on`, so it must not satisfy the gate for that date.
        row = self.store.query_one(
            "SELECT MAX(expires_on) AS exp FROM vaccinations "
            "WHERE pet_id=? AND kind=? AND "
            "(given_on IS NULL OR given_on<=?)",
            (pet_id, kind, on.isoformat()))
        expires = row["exp"] if row else None
        if not expires:
            return {"kind": kind, "status": "missing", "expires_on": None,
                    "days_left": None}
        exp_date = d.parse_date(expires)
        days = (exp_date - on).days
        warn = self._int_setting("vaccination_warn_days")
        status = "expired" if days < 0 else \
            ("expiring_soon" if days <= warn else "valid")
        return {"kind": kind, "status": status, "expires_on": expires,
                "days_left": days}

    def _vaccination_gate(self, pet, on_date):
        """Return warning text; raise ConflictError when policy blocks."""
        status = self.vaccination_status(pet["id"], "rabies", on=on_date)
        if status["status"] in ("missing", "expired"):
            if status["status"] == "missing":
                detail = "no rabies vaccination on record"
            elif d.parse_date(status["expires_on"]) >= date.today():
                detail = (f"rabies vaccination expires on "
                          f"{status['expires_on']}, before "
                          f"{on_date.isoformat()} (cover must run through "
                          "that date)")
            else:
                detail = (f"rabies vaccination expired on "
                          f"{status['expires_on']}")
            if self.get_setting("rabies_policy") == "block":
                raise ConflictError(
                    f"Pet {pet['name']}: {detail}. Booking blocked by "
                    "rabies policy.")
            return f"WARNING: {detail}."
        if status["status"] == "expiring_soon":
            return (f"Rabies vaccination expires on {status['expires_on']} "
                    f"({status['days_left']} days).")
        return ""

    def expiring_vaccinations(self, within_days=30, on=None):
        within = d.validate_int(within_days, "within_days", minimum=0,
                                maximum=3650)
        on = d.parse_date(on) if on else date.today()
        until = d.add_days(on, within).isoformat()
        # One row per pet+kind: the latest-expiry record that has
        # actually been given by `on` (ties broken by newest record),
        # so a superseded or duplicate record never double-lists a pet.
        rows = self.store.query(
            "SELECT v.*, p.name AS pet_name, p.customer_id, "
            "c.name AS customer_name, c.phone AS customer_phone "
            "FROM vaccinations v JOIN pets p ON p.id=v.pet_id "
            "JOIN customers c ON c.id=p.customer_id "
            "WHERE p.active=1 AND v.expires_on<=? "
            "AND (v.given_on IS NULL OR v.given_on<=?) "
            "AND v.id=(SELECT id FROM vaccinations "
            "WHERE pet_id=v.pet_id AND kind=v.kind "
            "AND (given_on IS NULL OR given_on<=?) "
            "ORDER BY expires_on DESC, id DESC LIMIT 1) "
            "ORDER BY v.expires_on", (until, on.isoformat(),
                                      on.isoformat()))
        for row in rows:
            row["days_left"] = (d.parse_date(row["expires_on"]) - on).days
            row["overdue"] = row["days_left"] < 0
        return rows

    # ---------- staff / shifts / stations / kennels / services ----------
    def add_staff(self, name, role="groomer", phone="", email="", skills=()):
        skill_list = d.validate_skills(skills)
        sid = self.store.execute(
            "INSERT INTO staff(name,role,phone,email,skills) "
            "VALUES(?,?,?,?,?)",
            (d.validate_name(name),
             d.validate_choice(role, "role", d.STAFF_ROLES),
             d.validate_phone(phone), d.validate_email(email),
             ",".join(skill_list)))
        return self.get_staff(sid)

    def get_staff(self, staff_id):
        member = self._get("staff", staff_id, "staff")
        member["skills"] = d.validate_skills(member["skills"])
        return member

    def list_staff(self, active_only=False, role=None):
        where, params = [], []
        if active_only:
            where.append("active=1")
        if role:
            where.append("role=?")
            params.append(d.validate_choice(role, "role", d.STAFF_ROLES))
        rows = self._list("staff", " AND ".join(where), params, order="name")
        for row in rows:
            row["skills"] = d.validate_skills(row["skills"])
        return rows

    def update_staff(self, staff_id, **fields):
        if "name" in fields:
            fields["name"] = d.validate_name(fields["name"])
        if "role" in fields:
            fields["role"] = d.validate_choice(fields["role"], "role",
                                               d.STAFF_ROLES)
        if "phone" in fields:
            fields["phone"] = d.validate_phone(fields["phone"])
        if "email" in fields:
            fields["email"] = d.validate_email(fields["email"])
        if "skills" in fields:
            fields["skills"] = ",".join(d.validate_skills(fields["skills"]))
        if "active" in fields:
            fields["active"] = int(d.validate_bool(fields["active"], "active"))
        updated = self._update("staff", staff_id, "staff", fields,
                               ("name", "role", "phone", "email", "skills",
                                "active"))
        return self.get_staff(updated["id"])

    def add_shift(self, staff_id, work_date, start_time, end_time, notes=""):
        self.get_staff(staff_id)
        day = d.parse_date(work_date)
        start = d.parse_time_of_day(start_time, "start_time")
        end = d.parse_time_of_day(end_time, "end_time")
        if d.time_to_minutes(end) <= d.time_to_minutes(start):
            raise ValidationError("Shift end must be after start.")
        overlap = self.store.query_one(
            "SELECT id FROM shifts WHERE staff_id=? AND work_date=? "
            "AND status='assigned' AND start_time<? AND end_time>?",
            (staff_id, day.isoformat(), end, start))
        if overlap:
            raise ConflictError("Shift overlaps an existing shift that day.")
        sid = self.store.execute(
            "INSERT INTO shifts(staff_id,work_date,start_time,end_time,notes) "
            "VALUES(?,?,?,?,?)",
            (staff_id, day.isoformat(), start, end,
             d.validate_text(notes, "notes")))
        return self._get("shifts", sid, "shift")

    def list_shifts(self, staff_id=None, work_date=None):
        where, params = [], []
        if staff_id is not None:
            where.append("staff_id=?")
            params.append(d.validate_id(staff_id, "staff_id"))
        if work_date:
            where.append("work_date=?")
            params.append(d.parse_date(work_date).isoformat())
        return self._list("shifts", " AND ".join(where), params,
                          order="work_date, start_time")

    def cancel_shift(self, shift_id):
        shift = self._get("shifts", shift_id, "shift")
        if shift["status"] == "cancelled":
            raise ConflictError("Shift is already cancelled.")
        self.store.execute("UPDATE shifts SET status='cancelled' WHERE id=?",
                           (shift_id,))
        return self._get("shifts", shift_id, "shift")

    def add_station(self, name, max_size_class="XL", kind="grooming_table"):
        try:
            sid = self.store.execute(
                "INSERT INTO stations(name,max_size_class,kind) "
                "VALUES(?,?,?)",
                (d.validate_name(name),
                 d.validate_choice(max_size_class, "max_size_class",
                                   d.SIZE_CLASSES),
                 d.validate_text(kind, "kind", max_length=60)))
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"Station already exists: {name}") from None
            raise
        return self._get("stations", sid, "station")

    def list_stations(self, active_only=False):
        return self._list("stations", "active=1" if active_only else "",
                          order="name")

    def update_station(self, station_id, **fields):
        if "max_size_class" in fields:
            fields["max_size_class"] = d.validate_choice(
                fields["max_size_class"], "max_size_class", d.SIZE_CLASSES)
        if "active" in fields:
            fields["active"] = int(d.validate_bool(fields["active"], "active"))
        if "name" in fields:
            fields["name"] = d.validate_name(fields["name"])
        if "kind" in fields:
            fields["kind"] = d.validate_text(fields["kind"], "kind",
                                             max_length=60)
        return self._update("stations", station_id, "station", fields,
                            ("name", "max_size_class", "kind", "active"))

    def add_kennel(self, name, size_class="M", nightly_rate_cents=0):
        try:
            kid = self.store.execute(
                "INSERT INTO kennels(name,size_class,nightly_rate_cents) "
                "VALUES(?,?,?)",
                (d.validate_name(name),
                 d.validate_choice(size_class, "size_class", d.SIZE_CLASSES),
                 d.validate_cents(nightly_rate_cents, "nightly_rate_cents")))
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"Kennel already exists: {name}") from None
            raise
        return self._get("kennels", kid, "kennel")

    def list_kennels(self, active_only=False):
        return self._list("kennels", "active=1" if active_only else "",
                          order="name")

    def update_kennel(self, kennel_id, **fields):
        if "size_class" in fields:
            fields["size_class"] = d.validate_choice(
                fields["size_class"], "size_class", d.SIZE_CLASSES)
        if "nightly_rate_cents" in fields:
            fields["nightly_rate_cents"] = d.validate_cents(
                fields["nightly_rate_cents"], "nightly_rate_cents")
        if "active" in fields:
            fields["active"] = int(d.validate_bool(fields["active"], "active"))
        if "name" in fields:
            fields["name"] = d.validate_name(fields["name"])
        return self._update("kennels", kennel_id, "kennel", fields,
                            ("name", "size_class", "nightly_rate_cents",
                             "active"))

    def add_service(self, name, category="other", is_addon=False,
                    base_minutes=60, extra_minutes_per_size=15,
                    price_s_cents=0, price_m_cents=None, price_l_cents=None,
                    price_xl_cents=None, required_skill="", species="",
                    description=""):
        # Unspecified larger tiers default to the previous tier's price.
        price_s = d.validate_cents(price_s_cents, "price_s_cents")
        price_m = price_s if price_m_cents is None else \
            d.validate_cents(price_m_cents, "price_m_cents")
        price_l = price_m if price_l_cents is None else \
            d.validate_cents(price_l_cents, "price_l_cents")
        price_xl = price_l if price_xl_cents is None else \
            d.validate_cents(price_xl_cents, "price_xl_cents")
        if not (price_s <= price_m <= price_l <= price_xl):
            raise ValidationError(
                "Size price tiers must not decrease (S<=M<=L<=XL).")
        if required_skill:
            d.validate_choice(required_skill, "required_skill", d.SKILLS)
        species_list = []
        if species:
            raw = species if isinstance(species, (list, tuple)) else \
                [p.strip() for p in str(species).split(",") if p.strip()]
            for item in raw:
                species_list.append(d.validate_choice(item, "species",
                                                      d.SPECIES))
        try:
            sid = self.store.execute(
                "INSERT INTO grooming_services(name,category,is_addon,"
                "base_minutes,extra_minutes_per_size,price_s_cents,"
                "price_m_cents,price_l_cents,price_xl_cents,required_skill,"
                "species,description) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (d.validate_name(name),
                 d.validate_choice(category, "category",
                                   d.SERVICE_CATEGORIES),
                 int(d.validate_bool(is_addon, "is_addon")),
                 d.validate_int(base_minutes, "base_minutes", minimum=5,
                                maximum=720),
                 d.validate_int(extra_minutes_per_size,
                                "extra_minutes_per_size", minimum=0,
                                maximum=240),
                 price_s, price_m, price_l, price_xl,
                 required_skill, ",".join(species_list),
                 d.validate_text(description, "description")))
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ConflictError(f"Service already exists: {name}") from None
            raise
        return self.get_service(sid)

    def get_service(self, service_id):
        service = self._get("grooming_services", service_id, "service")
        service["is_addon"] = bool(service["is_addon"])
        service["species"] = [s for s in service["species"].split(",") if s]
        service["prices_by_size"] = {
            "S": service["price_s_cents"], "M": service["price_m_cents"],
            "L": service["price_l_cents"], "XL": service["price_xl_cents"]}
        service["durations_by_size"] = {
            cls: d.service_duration_minutes(
                service["base_minutes"],
                service["extra_minutes_per_size"], cls)
            for cls in d.SIZE_CLASSES}
        return service

    def list_services(self, active_only=False, addons=None):
        where, params = [], []
        if active_only:
            where.append("active=1")
        if addons is not None:
            where.append("is_addon=?")
            params.append(int(bool(addons)))
        rows = self._list("grooming_services", " AND ".join(where), params,
                          order="is_addon, name")
        return [self.get_service(r["id"]) for r in rows]

    def update_service(self, service_id, **fields):
        current = self._get("grooming_services", service_id, "service")
        merged = dict(current)
        merged.update(fields)
        prices = [merged["price_s_cents"], merged["price_m_cents"],
                  merged["price_l_cents"], merged["price_xl_cents"]]
        for price in prices:
            d.validate_cents(price, "price_cents")
        if prices != sorted(prices):
            raise ValidationError(
                "Size price tiers must not decrease (S<=M<=L<=XL).")
        if "category" in fields:
            fields["category"] = d.validate_choice(
                fields["category"], "category", d.SERVICE_CATEGORIES)
        if "required_skill" in fields and fields["required_skill"]:
            d.validate_choice(fields["required_skill"], "required_skill",
                              d.SKILLS)
        if "base_minutes" in fields:
            fields["base_minutes"] = d.validate_int(
                fields["base_minutes"], "base_minutes", minimum=5,
                maximum=720)
        if "extra_minutes_per_size" in fields:
            fields["extra_minutes_per_size"] = d.validate_int(
                fields["extra_minutes_per_size"], "extra_minutes_per_size",
                minimum=0, maximum=240)
        if "active" in fields:
            fields["active"] = int(d.validate_bool(fields["active"], "active"))
        if "is_addon" in fields:
            fields["is_addon"] = int(d.validate_bool(fields["is_addon"],
                                                     "is_addon"))
        if "name" in fields:
            fields["name"] = d.validate_name(fields["name"])
        if "description" in fields:
            fields["description"] = d.validate_text(fields["description"],
                                                    "description")
        if "species" in fields:
            raw = fields["species"]
            items = raw if isinstance(raw, (list, tuple)) else \
                [p.strip() for p in str(raw).split(",") if p.strip()]
            fields["species"] = ",".join(
                d.validate_choice(i, "species", d.SPECIES) for i in items)
        updated = self._update(
            "grooming_services", service_id, "service", fields,
            ("name", "category", "is_addon", "base_minutes",
             "extra_minutes_per_size", "price_s_cents", "price_m_cents",
             "price_l_cents", "price_xl_cents", "required_skill", "species",
             "description", "active"))
        return self.get_service(updated["id"])

    def quote_service(self, service_id, pet_id):
        """Price + duration of a service for a specific pet."""
        service = self.get_service(service_id)
        pet = self.get_pet(pet_id)
        size = pet["size_class"]
        return {"service_id": service_id, "pet_id": pet_id,
                "size_class": size,
                "price_cents": service["prices_by_size"][size],
                "duration_minutes": service["durations_by_size"][size]}

    # ---------- invoices / payments / loyalty (internal core) ----------
    def _loyalty_move(self, conn, customer_id, delta, reason, invoice_id=None):
        row = conn.execute("SELECT loyalty_points FROM customers WHERE id=?",
                           (customer_id,)).fetchone()
        balance = row[0] + delta
        if balance < 0:
            raise ConflictError("Not enough loyalty points.")
        conn.execute("UPDATE customers SET loyalty_points=? WHERE id=?",
                     (balance, customer_id))
        conn.execute(
            "INSERT INTO loyalty_ledger(customer_id,delta_points,"
            "balance_after,reason,invoice_id) VALUES(?,?,?,?,?)",
            (customer_id, delta, balance, reason, invoice_id))
        return balance

    def adjust_loyalty(self, customer_id, delta_points, reason="adjustment"):
        self.get_customer(customer_id)
        delta = d.validate_int(delta_points, "delta_points",
                               minimum=-d.MAX_QUANTITY,
                               maximum=d.MAX_QUANTITY)
        if delta == 0:
            raise ValidationError("delta_points must not be zero.")
        with self.store.transaction() as conn:
            balance = self._loyalty_move(
                conn, customer_id, delta,
                d.validate_text(reason, "reason", max_length=200))
        return {"customer_id": customer_id, "loyalty_points": balance}

    def list_loyalty(self, customer_id):
        return self._list("loyalty_ledger", "customer_id=?",
                          [d.validate_id(customer_id, "customer_id")],
                          order="id DESC")

    def _maybe_earn_loyalty(self, conn, invoice):
        if not invoice["customer_id"] or invoice["status"] != "paid":
            return
        if invoice.get("is_cancellation_fee"):
            return  # cancellation/no-show fees never earn points
        exists = conn.execute(
            "SELECT id FROM loyalty_ledger WHERE invoice_id=? AND "
            "reason LIKE 'earn%'", (invoice["id"],)).fetchone()
        if exists:
            return
        points = d.loyalty_points_earned(invoice["gross_cents"])
        if points:
            self._loyalty_move(conn, invoice["customer_id"], points,
                               f"earn invoice {invoice['id']}",
                               invoice["id"])

    def _create_invoice(self, conn, *, customer, kind, lines,
                        loyalty_points_redeem=0, payment_cents=None,
                        payment_method="cash", deposit_applied_cents=0,
                        appointment_id=None, boarding_stay_id=None,
                        issued_on=None, notes="", enforce_credit=True,
                        is_cancellation_fee=False):
        """lines: dicts kind/product_id/service_id/description/qty/
        unit_price_cents/discount_percent, optionally _allocations
        [(batch, qty), ...] for product lines. deposit_applied_cents is
        the deposit money available: it is capped at the invoice gross
        and any excess is returned as deposit_refund_due_cents.
        Returns invoice dict."""
        if not lines:
            raise ValidationError("Invoice needs at least one line.")
        totals = d.totals_from_lines(
            [(l["qty"], l["unit_price_cents"], l.get("discount_percent", 0))
             for l in lines])
        redeem = d.validate_int(loyalty_points_redeem,
                                "loyalty_points_redeem", minimum=0,
                                maximum=d.MAX_QUANTITY)
        loyalty_discount = 0
        if redeem:
            if not customer:
                raise ValidationError(
                    "Loyalty redemption needs a known customer.")
            fresh = _row(conn, "customers", customer["id"], "customer")
            cap = d.loyalty_max_redeem_points(fresh["loyalty_points"],
                                              totals["gross_cents"])
            if redeem > cap:
                raise ConflictError(
                    f"Can redeem at most {cap} points on this invoice "
                    f"(balance and {d.LOYALTY_REDEEM_CAP_PERCENT}% cap).")
            loyalty_discount = redeem * d.LOYALTY_POINT_VALUE_CENTS
        gross = totals["gross_cents"] - loyalty_discount
        net, vat, gross = d.vat_split(gross)
        deposit_available = d.validate_cents(deposit_applied_cents,
                                             "deposit_applied_cents")
        # Loyalty redemption (or a fee smaller than the deposit) can
        # shrink the gross below the deposit already paid: apply only
        # up to the gross and report the excess as refund due instead
        # of getting stuck / over-linking payments.
        deposit_applied = min(deposit_available, gross)
        deposit_refund_due = deposit_available - deposit_applied
        remaining = gross - deposit_applied
        if payment_cents is None:
            payment = remaining
        else:
            payment = d.validate_cents(payment_cents, "payment_cents")
            if payment > remaining:
                raise ConflictError("Payment exceeds amount due (overpayment).")
        d.validate_choice(payment_method, "payment_method", d.PAYMENT_METHODS)
        unpaid = remaining - payment
        if unpaid > 0:
            if not customer:
                raise ConflictError(
                    "Anonymous sale must be paid in full.")
            fresh = _row(conn, "customers", customer["id"], "customer")
            open_balance = conn.execute(
                "SELECT COALESCE(SUM(gross_cents-paid_cents),0) FROM "
                "invoices WHERE customer_id=? AND status='open'",
                (customer["id"],)).fetchone()[0]
            if enforce_credit and open_balance + unpaid > fresh["credit_limit_cents"]:
                raise ConflictError(
                    f"Credit limit exceeded: open {open_balance} + new "
                    f"unpaid {unpaid} > limit "
                    f"{fresh['credit_limit_cents']} cents.")
        issued = d.parse_date(issued_on) if issued_on else date.today()
        terms = customer["payment_terms_days"] if customer else 0
        due = d.add_days(issued, terms)
        paid_total = deposit_applied + payment
        status = "paid" if paid_total >= gross else "open"
        cur = conn.execute(
            "INSERT INTO invoices(customer_id,kind,status,issued_on,due_on,"
            "subtotal_cents,discount_cents,loyalty_discount_cents,net_cents,"
            "vat_cents,gross_cents,paid_cents,appointment_id,"
            "boarding_stay_id,is_cancellation_fee,notes) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (customer["id"] if customer else None, kind, status,
             issued.isoformat(), due.isoformat(), totals["subtotal_cents"],
             totals["discount_cents"], loyalty_discount, net, vat, gross,
             paid_total, appointment_id, boarding_stay_id,
             int(is_cancellation_fee), d.validate_text(notes, "notes")))
        invoice_id = cur.lastrowid
        for line in lines:
            cur = conn.execute(
                "INSERT INTO invoice_lines(invoice_id,kind,product_id,"
                "service_id,description,qty,unit_price_cents,"
                "discount_percent,line_gross_cents) VALUES(?,?,?,?,?,?,?,?,?)",
                (invoice_id, line.get("kind", "product"),
                 line.get("product_id"), line.get("service_id"),
                 line.get("description", ""), line["qty"],
                 line["unit_price_cents"], line.get("discount_percent", 0),
                 d.line_gross_cents(line["qty"], line["unit_price_cents"],
                                    line.get("discount_percent", 0))))
            line_id = cur.lastrowid
            for batch, taken in line.get("_allocations", ()):
                conn.execute(
                    "INSERT INTO invoice_line_batches(invoice_line_id,"
                    "batch_id,qty,expires_on,unit_cost_cents,lot_code) "
                    "VALUES(?,?,?,?,?,?)",
                    (line_id, batch["id"], taken, batch["expires_on"],
                     batch["unit_cost_cents"], batch.get("lot_code", "")))
        if deposit_applied:
            # Link the original deposit payment(s) to this invoice
            # instead of recording the money twice -- but only up to
            # the amount actually applied. A payment larger than the
            # remaining applied amount is split: the excess stays
            # unlinked as refund due, so linked payments never sum
            # above the invoice gross.
            linked = 0
            if appointment_id:
                to_link = deposit_applied
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM payments WHERE appointment_id=? "
                    "AND invoice_id IS NULL AND kind='deposit' "
                    "ORDER BY id", (appointment_id,))]
                for row in rows:
                    if to_link <= 0:
                        break
                    if row["amount_cents"] <= to_link:
                        conn.execute(
                            "UPDATE payments SET invoice_id=? WHERE id=?",
                            (invoice_id, row["id"]))
                        linked += row["amount_cents"]
                        to_link -= row["amount_cents"]
                    else:
                        conn.execute(
                            "UPDATE payments SET amount_cents=? WHERE id=?",
                            (row["amount_cents"] - to_link, row["id"]))
                        conn.execute(
                            "INSERT INTO payments(invoice_id,"
                            "appointment_id,customer_id,kind,method,"
                            "amount_cents,paid_on,notes) "
                            "VALUES(?,?,?,'deposit',?,?,?,?)",
                            (invoice_id, appointment_id,
                             row["customer_id"], row["method"], to_link,
                             row["paid_on"],
                             "Deposit applied (split; remainder is "
                             "refund due)"))
                        linked += to_link
                        to_link = 0
            if linked < deposit_applied:
                conn.execute(
                    "INSERT INTO payments(invoice_id,appointment_id,"
                    "customer_id,kind,method,amount_cents,paid_on,notes) "
                    "VALUES(?,?,?,'deposit',?,?,?,?)",
                    (invoice_id, appointment_id,
                     customer["id"] if customer else None, payment_method,
                     deposit_applied - linked, issued.isoformat(),
                     "Deposit applied at checkout"))
        if payment:
            conn.execute(
                "INSERT INTO payments(invoice_id,appointment_id,customer_id,"
                "kind,method,amount_cents,paid_on) "
                "VALUES(?,?,?,'payment',?,?,?)",
                (invoice_id, appointment_id,
                 customer["id"] if customer else None, payment_method,
                 payment, issued.isoformat()))
        if redeem:
            self._loyalty_move(conn, customer["id"], -redeem,
                               f"redeem invoice {invoice_id}", invoice_id)
        invoice = _row(conn, "invoices", invoice_id, "invoice")
        invoice["deposit_applied_cents"] = deposit_applied
        invoice["deposit_refund_due_cents"] = deposit_refund_due
        self._maybe_earn_loyalty(conn, invoice)
        return invoice

    def get_invoice(self, invoice_id):
        invoice = self._get("invoices", invoice_id, "invoice")
        invoice["lines"] = self.store.query(
            "SELECT * FROM invoice_lines WHERE invoice_id=? ORDER BY id",
            (invoice_id,))
        invoice["payments"] = self.store.query(
            "SELECT * FROM payments WHERE invoice_id=? ORDER BY id",
            (invoice_id,))
        invoice["balance_cents"] = invoice["gross_cents"] - \
            invoice["paid_cents"] if invoice["status"] != "void" else 0
        invoice["deposit_applied_cents"] = sum(
            p["amount_cents"] for p in invoice["payments"]
            if p["kind"] == "deposit")
        return invoice

    def list_invoices(self, customer_id=None, status=None, kind=None):
        where, params = [], []
        if customer_id is not None:
            where.append("customer_id=?")
            params.append(d.validate_id(customer_id, "customer_id"))
        if status:
            where.append("status=?")
            params.append(d.validate_choice(status, "status",
                                            d.INVOICE_STATUSES))
        if kind:
            where.append("kind=?")
            params.append(d.validate_choice(kind, "kind", d.INVOICE_KINDS))
        return self._list("invoices", " AND ".join(where), params,
                          order="id DESC")

    def record_payment(self, invoice_id, amount_cents, method="cash",
                       paid_on=None, notes=""):
        amount = d.validate_cents(amount_cents, "amount_cents",
                                  allow_zero=False)
        d.validate_choice(method, "method", d.PAYMENT_METHODS)
        paid_date = d.parse_date(paid_on) if paid_on else date.today()
        with self.store.transaction() as conn:
            invoice = _row(conn, "invoices", d.validate_id(invoice_id),
                           "invoice")
            if invoice["status"] == "void":
                raise ConflictError("Cannot pay a void invoice.")
            balance = invoice["gross_cents"] - invoice["paid_cents"]
            if balance <= 0:
                raise ConflictError("Invoice is already fully paid.")
            if amount > balance:
                raise ConflictError(
                    f"Overpayment: balance is {balance} cents.")
            conn.execute(
                "INSERT INTO payments(invoice_id,customer_id,kind,method,"
                "amount_cents,paid_on,notes) VALUES(?,?,'payment',?,?,?,?)",
                (invoice_id, invoice["customer_id"], method, amount,
                 paid_date.isoformat(), d.validate_text(notes, "notes")))
            new_paid = invoice["paid_cents"] + amount
            status = "paid" if new_paid >= invoice["gross_cents"] else "open"
            conn.execute("UPDATE invoices SET paid_cents=?, status=? "
                         "WHERE id=?", (new_paid, status, invoice_id))
            updated = _row(conn, "invoices", invoice_id, "invoice")
            self._maybe_earn_loyalty(conn, updated)
        return self.get_invoice(invoice_id)

    def _restock_voided_line(self, conn, invoice, line):
        """Return a voided product line to its ORIGINAL batches.

        Allocations recorded at sale time carry the original expiry
        and cost, so near-expiry stock comes back near-expiry and
        stock that expired meanwhile comes back expired (unsellable),
        never as a fresh full-shelf-life batch. Legacy lines without
        allocations fall back to the movement ledger, then to a batch
        expiring today (still never a fresh shelf life)."""
        allocations = [dict(r) for r in conn.execute(
            "SELECT * FROM invoice_line_batches WHERE invoice_line_id=? "
            "ORDER BY id", (line["id"],))]
        if not allocations:
            moves = [dict(r) for r in conn.execute(
                "SELECT batch_id, SUM(-delta_qty) AS qty FROM "
                "stock_movements WHERE kind='sale' AND product_id=? AND "
                "((ref_type='pos_sale' AND ref_id=?) OR "
                "(ref_type='appointment' AND ref_id=?)) "
                "GROUP BY batch_id",
                (line["product_id"], invoice["id"],
                 invoice["appointment_id"]))]
            for move in moves:
                if move["batch_id"] and move["qty"] > 0:
                    batch = _row(conn, "batches", move["batch_id"], "batch")
                    allocations.append({
                        "batch_id": batch["id"],
                        "qty": min(move["qty"], line["qty"]),
                        "expires_on": batch["expires_on"],
                        "unit_cost_cents": batch["unit_cost_cents"],
                        "lot_code": batch["lot_code"]})
        remaining = line["qty"]
        for alloc in allocations:
            if remaining <= 0:
                break
            qty = min(alloc["qty"], remaining)
            remaining -= qty
            batch = conn.execute("SELECT * FROM batches WHERE id=?",
                                 (alloc["batch_id"],)).fetchone()
            if batch is not None:
                conn.execute(
                    "UPDATE batches SET qty_remaining=qty_remaining+? "
                    "WHERE id=?", (qty, alloc["batch_id"]))
                batch_id = alloc["batch_id"]
                expired = alloc["expires_on"] < date.today().isoformat()
                self._movement(
                    conn, line["product_id"], batch_id, qty, "return",
                    "void restock to original batch"
                    + (" (expired; not sellable)" if expired else ""),
                    "invoice", invoice["id"])
            else:
                product = _row(conn, "products", line["product_id"],
                               "product")
                self._insert_batch(
                    conn, product, qty, date.today().isoformat(),
                    alloc["expires_on"], alloc["unit_cost_cents"],
                    lot_code=alloc["lot_code"] or f"VOID-{invoice['id']}",
                    kind="return", ref_type="invoice",
                    ref_id=invoice["id"])
        if remaining > 0:
            product = _row(conn, "products", line["product_id"], "product")
            today = date.today()
            self._insert_batch(
                conn, product, remaining, today.isoformat(),
                today.isoformat(), product["cost_cents"],
                lot_code=f"VOID-{invoice['id']}", kind="return",
                ref_type="invoice", ref_id=invoice["id"])

    def void_invoice(self, invoice_id, restock=True):
        with self.store.transaction() as conn:
            invoice = _row(conn, "invoices", d.validate_id(invoice_id),
                           "invoice")
            if invoice["status"] == "void":
                raise ConflictError("Invoice is already void.")
            if invoice["paid_cents"] > 0:
                raise ConflictError(
                    "Cannot void an invoice with payments; refund first "
                    "outside this tool and record a manual adjustment.")
            lines = [dict(r) for r in conn.execute(
                "SELECT * FROM invoice_lines WHERE invoice_id=?",
                (invoice_id,))]
            # Restore redeemed loyalty points.
            redeemed = conn.execute(
                "SELECT COALESCE(SUM(-delta_points),0) FROM loyalty_ledger "
                "WHERE invoice_id=? AND delta_points<0",
                (invoice_id,)).fetchone()[0]
            if redeemed and invoice["customer_id"]:
                self._loyalty_move(conn, invoice["customer_id"], redeemed,
                                   f"void invoice {invoice_id} restore",
                                   invoice_id)
            if restock:
                for line in lines:
                    if line["kind"] == "product" and line["product_id"]:
                        self._restock_voided_line(conn, invoice, line)
            conn.execute("UPDATE invoices SET status='void' WHERE id=?",
                         (invoice_id,))
            # Do not orphan the appointment/stay pointing at a void
            # invoice: return it to its pre-checkout state so it can
            # be checked out again. A voided cancellation-fee invoice
            # only unlinks; the appointment stays cancelled/no_show.
            if invoice["appointment_id"]:
                appt = _row(conn, "appointments",
                            invoice["appointment_id"], "appointment")
                if appt["invoice_id"] == invoice_id:
                    if appt["status"] == "checked_out":
                        conn.execute(
                            "UPDATE appointments SET status='done', "
                            "invoice_id=NULL WHERE id=?", (appt["id"],))
                    else:
                        conn.execute(
                            "UPDATE appointments SET invoice_id=NULL "
                            "WHERE id=?", (appt["id"],))
            if invoice["boarding_stay_id"]:
                stay = _row(conn, "boarding_stays",
                            invoice["boarding_stay_id"], "boarding stay")
                if stay["invoice_id"] == invoice_id and \
                        stay["status"] == "checked_out":
                    conn.execute(
                        "UPDATE boarding_stays SET status='checked_in', "
                        "invoice_id=NULL, actual_checkout_date=NULL "
                        "WHERE id=?", (stay["id"],))
        return self.get_invoice(invoice_id)

    # ---------- POS retail sale ----------
    def pos_sale(self, lines, customer_id=None, payment_cents=None,
                 payment_method="cash", loyalty_points_redeem=0,
                 discount_percent=None, sold_on=None, notes=""):
        """lines: [{product_id, qty}]. Consumes stock FEFO."""
        if not lines:
            raise ValidationError("Sale needs at least one line.")
        customer = self.get_customer(customer_id) if customer_id else None
        if customer and not customer["active"]:
            raise ConflictError("Customer is inactive.")
        if discount_percent is None:
            discount = customer["discount_percent"] if customer else 0
        else:
            discount = d.validate_int(discount_percent, "discount_percent",
                                      minimum=0, maximum=100)
        sold = d.parse_date(sold_on) if sold_on else date.today()
        if sold != date.today():
            # A backdated sale could sell stock that is expired today
            # (and a future-dated one is not a sale yet). Sales are
            # recorded on the day they happen.
            raise ValidationError(
                "sold_on must be today; backdated or future-dated "
                "sales are not accepted.")
        if not isinstance(lines, (list, tuple)):
            raise ValidationError("Sale lines must be a list.")
        merged = {}
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError(
                    "Each sale line must be an object with product_id "
                    "and qty.")
            pid = d.validate_id(line.get("product_id"), "product_id")
            qty = d.validate_int(line.get("qty"), "qty", minimum=1,
                                 maximum=d.MAX_QUANTITY)
            merged[pid] = merged.get(pid, 0) + qty
        with self.store.transaction() as conn:
            invoice_lines = []
            for pid, qty in merged.items():
                product = _row(conn, "products", pid, "product")
                if not product["active"]:
                    raise ConflictError(
                        f"Product {product['name']} is inactive.")
                allocations = self._consume_fefo(
                    conn, pid, qty, sold, "sale", ref_type="pos_sale")
                invoice_lines.append({
                    "kind": "product", "product_id": pid,
                    "description": product["name"], "qty": qty,
                    "unit_price_cents": product["price_cents"],
                    "discount_percent": discount,
                    "_allocations": allocations})
            invoice = self._create_invoice(
                conn, customer=customer, kind="retail",
                lines=invoice_lines,
                loyalty_points_redeem=loyalty_points_redeem,
                payment_cents=payment_cents, payment_method=payment_method,
                issued_on=sold, notes=notes)
            # Back-fill movement references with the invoice id.
            conn.execute(
                "UPDATE stock_movements SET ref_id=? WHERE ref_type='pos_sale' "
                "AND ref_id IS NULL", (invoice["id"],))
        return self.get_invoice(invoice["id"])

    # ---------- grooming appointments ----------
    def _check_overlap(self, conn, column, value, starts, ends,
                       exclude_id=None):
        if value is None:
            return
        placeholders = ",".join("?" * len(d.APPT_ACTIVE))
        sql = (f"SELECT id, starts_at, ends_at FROM appointments WHERE "
               f"{column}=? AND status IN ({placeholders}) AND "
               f"starts_at<? AND ends_at>?")
        params = [value, *d.APPT_ACTIVE, d.format_datetime(ends),
                  d.format_datetime(starts)]
        if exclude_id:
            sql += " AND id<>?"
            params.append(exclude_id)
        clash = conn.execute(sql, params).fetchone()
        if clash:
            label = "Groomer" if column == "groomer_id" else "Station"
            raise ConflictError(
                f"{label} is already booked {clash[1]} to {clash[2]} "
                f"(appointment {clash[0]}).")

    def book_appointment(self, pet_id, service_ids, starts_at,
                         groomer_id=None, station_id=None, notes="",
                         discount_percent=None):
        """service_ids: list of ids or {service_id, qty} dicts.
        At least one non-addon service is required."""
        pet = self.get_pet(pet_id)
        if not pet["active"]:
            raise ConflictError("Pet is inactive.")
        customer = self.get_customer(pet["customer_id"])
        if not customer["active"]:
            raise ConflictError("Customer is inactive.")
        starts = d.parse_datetime(starts_at)
        if starts < datetime.now() - timedelta(minutes=5):
            raise ValidationError("Appointment start is in the past.")
        if not service_ids:
            raise ValidationError("Appointment needs at least one service.")
        parsed = []
        for item in service_ids:
            if isinstance(item, dict):
                sid = d.validate_id(item.get("service_id"), "service_id")
                qty = d.validate_int(item.get("qty", 1), "qty", minimum=1,
                                     maximum=20)
            else:
                sid, qty = d.validate_id(item, "service_id"), 1
            parsed.append((sid, qty))
        warning = self._vaccination_gate(pet, starts.date())
        size = pet["size_class"]
        lines, duration, has_main = [], 0, False
        for sid, qty in parsed:
            service = self.get_service(sid)
            if not service["active"]:
                raise ConflictError(f"Service {service['name']} is inactive.")
            if service["species"] and pet["species"] not in service["species"]:
                raise ValidationError(
                    f"Service {service['name']} is not offered for "
                    f"{pet['species']}s.")
            if not service["is_addon"]:
                has_main = True
            minutes = service["durations_by_size"][size]
            duration += minutes * qty
            lines.append({"service": service, "qty": qty,
                          "unit_price_cents":
                              service["prices_by_size"][size],
                          "duration_minutes": minutes})
        if not has_main:
            raise ValidationError(
                "Appointment needs at least one main service, not only "
                "add-ons.")
        ends = starts + timedelta(minutes=duration)
        if ends.date() != starts.date():
            raise ValidationError(
                "Appointment would run past midnight; book earlier or "
                "split services.")
        if groomer_id is not None:
            groomer = self.get_staff(groomer_id)
            if not groomer["active"]:
                raise ConflictError("Groomer is inactive.")
            if groomer["role"] not in d.GROOMING_ROLES:
                raise ConflictError(
                    f"{groomer['name']} is a {groomer['role']}, not a "
                    "groomer/bather, and cannot be booked to groom.")
            for line in lines:
                skill = line["service"]["required_skill"]
                if skill and skill not in groomer["skills"]:
                    raise ConflictError(
                        f"Groomer {groomer['name']} lacks required skill "
                        f"'{skill}' for {line['service']['name']}.")
            if self.get_setting("require_shift") == "1":
                # Coverage is the union of the day's shifts: an
                # appointment spanning two adjacent shifts is covered.
                start_m = starts.hour * 60 + starts.minute
                end_m = ends.hour * 60 + ends.minute
                intervals = sorted(
                    (d.time_to_minutes(r["start_time"]),
                     d.time_to_minutes(r["end_time"]))
                    for r in self.store.query(
                        "SELECT start_time, end_time FROM shifts WHERE "
                        "staff_id=? AND work_date=? AND "
                        "status='assigned'",
                        (groomer_id, starts.date().isoformat())))
                covered_until = start_m
                for shift_start, shift_end in intervals:
                    if shift_start <= covered_until < shift_end:
                        covered_until = max(covered_until, shift_end)
                if covered_until < end_m:
                    raise ConflictError(
                        "Groomer has no shift covering this appointment "
                        "(require_shift is on).")
        if station_id is not None:
            station = self._get("stations", station_id, "station")
            if not station["active"]:
                raise ConflictError("Station is inactive.")
            if d.size_index(station["max_size_class"]) < d.size_index(size):
                raise ConflictError(
                    f"Station {station['name']} fits up to "
                    f"{station['max_size_class']}, pet is {size}.")
        discount = customer["discount_percent"] \
            if discount_percent is None else d.validate_int(
                discount_percent, "discount_percent", minimum=0, maximum=100)
        totals = d.totals_from_lines(
            [(l["qty"], l["unit_price_cents"], discount) for l in lines])
        threshold = self._int_setting("deposit_threshold_cents")
        deposit_percent = self._int_setting("deposit_percent")
        needs_deposit = totals["gross_cents"] >= threshold or \
            customer["no_show_count"] >= d.NO_SHOW_DEPOSIT_THRESHOLD
        deposit_required = d.percent_of(totals["gross_cents"],
                                        deposit_percent) \
            if needs_deposit else 0
        status = "pending_deposit" if deposit_required else "booked"
        with self.store.transaction() as conn:
            self._check_overlap(conn, "groomer_id", groomer_id, starts, ends)
            self._check_overlap(conn, "station_id", station_id, starts, ends)
            pet_clash = conn.execute(
                "SELECT id FROM appointments WHERE pet_id=? AND status IN "
                f"({','.join('?' * len(d.APPT_ACTIVE))}) AND starts_at<? "
                "AND ends_at>?",
                (pet_id, *d.APPT_ACTIVE, d.format_datetime(ends),
                 d.format_datetime(starts))).fetchone()
            if pet_clash:
                raise ConflictError(
                    f"Pet already has appointment {pet_clash[0]} then.")
            cur = conn.execute(
                "INSERT INTO appointments(customer_id,pet_id,groomer_id,"
                "station_id,starts_at,ends_at,duration_minutes,status,"
                "subtotal_cents,discount_cents,net_cents,vat_cents,"
                "gross_cents,discount_percent,deposit_required_cents,"
                "vaccination_warning,"
                "notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (customer["id"], pet_id, groomer_id, station_id,
                 d.format_datetime(starts), d.format_datetime(ends),
                 duration, status, totals["subtotal_cents"],
                 totals["discount_cents"], totals["net_cents"],
                 totals["vat_cents"], totals["gross_cents"], discount,
                 deposit_required, warning, d.validate_text(notes, "notes")))
            appt_id = cur.lastrowid
            for line in lines:
                conn.execute(
                    "INSERT INTO appointment_lines(appointment_id,service_id,"
                    "qty,unit_price_cents,duration_minutes,line_gross_cents) "
                    "VALUES(?,?,?,?,?,?)",
                    (appt_id, line["service"]["id"], line["qty"],
                     line["unit_price_cents"], line["duration_minutes"],
                     d.line_gross_cents(line["qty"],
                                        line["unit_price_cents"], discount)))
        return self.get_appointment(appt_id)

    def get_appointment(self, appointment_id):
        appt = self._get("appointments", appointment_id, "appointment")
        appt["lines"] = self.store.query(
            "SELECT l.*, s.name AS service_name, s.is_addon FROM "
            "appointment_lines l JOIN grooming_services s "
            "ON s.id=l.service_id WHERE l.appointment_id=? ORDER BY l.id",
            (appointment_id,))
        pet = self._get("pets", appt["pet_id"], "pet")
        appt["pet_name"] = pet["name"]
        appt["size_class"] = d.size_class_for_weight(pet["weight_grams"])
        customer = self._get("customers", appt["customer_id"], "customer")
        appt["customer_name"] = customer["name"]
        appt["customer_phone"] = customer["phone"]
        appt["balance_due_cents"] = max(
            0, appt["gross_cents"] - appt["deposit_paid_cents"])
        return appt

    def list_appointments(self, status=None, on_date=None, groomer_id=None,
                          pet_id=None, customer_id=None):
        where, params = [], []
        if status:
            where.append("status=?")
            params.append(d.validate_choice(status, "status",
                                            d.APPT_STATUSES))
        if on_date:
            where.append("date(starts_at)=?")
            params.append(d.parse_date(on_date).isoformat())
        for column, value in (("groomer_id", groomer_id),
                              ("pet_id", pet_id),
                              ("customer_id", customer_id)):
            if value is not None:
                where.append(f"{column}=?")
                params.append(d.validate_id(value, column))
        rows = self._list("appointments", " AND ".join(where), params,
                          order="starts_at")
        return [self.get_appointment(r["id"]) for r in rows]

    def pay_deposit(self, appointment_id, amount_cents, method="cash",
                    paid_on=None):
        amount = d.validate_cents(amount_cents, "amount_cents",
                                  allow_zero=False)
        d.validate_choice(method, "method", d.PAYMENT_METHODS)
        paid_date = d.parse_date(paid_on) if paid_on else date.today()
        with self.store.transaction() as conn:
            appt = _row(conn, "appointments", d.validate_id(appointment_id),
                        "appointment")
            if appt["status"] not in ("pending_deposit", "booked"):
                raise ConflictError(
                    f"Cannot take a deposit for a {appt['status']} "
                    "appointment.")
            if appt["deposit_paid_cents"] + amount > appt["gross_cents"]:
                raise ConflictError("Deposit exceeds appointment total.")
            conn.execute(
                "INSERT INTO payments(appointment_id,customer_id,kind,"
                "method,amount_cents,paid_on) VALUES(?,?,'deposit',?,?,?)",
                (appointment_id, appt["customer_id"], method, amount,
                 paid_date.isoformat()))
            new_paid = appt["deposit_paid_cents"] + amount
            status = appt["status"]
            if status == "pending_deposit" and \
                    new_paid >= appt["deposit_required_cents"]:
                status = "booked"
            conn.execute(
                "UPDATE appointments SET deposit_paid_cents=?, status=? "
                "WHERE id=?", (new_paid, status, appointment_id))
        return self.get_appointment(appointment_id)

    def transition_appointment(self, appointment_id, new_status):
        d.validate_choice(new_status, "status", d.APPT_STATUSES)
        if new_status in ("cancelled", "no_show", "checked_out"):
            raise ValidationError(
                f"Use cancel_appointment / mark_no_show / "
                f"checkout_appointment for '{new_status}'.")
        with self.store.transaction() as conn:
            appt = _row(conn, "appointments", d.validate_id(appointment_id),
                        "appointment")
            if new_status not in d.APPT_TRANSITIONS[appt["status"]]:
                raise ConflictError(
                    f"Cannot move appointment from {appt['status']} to "
                    f"{new_status}.")
            if new_status == "checked_in":
                pet = _row(conn, "pets", appt["pet_id"], "pet")
                # Re-check rabies at the door (may have expired since booking).
                self._vaccination_gate(pet, date.today())
            conn.execute("UPDATE appointments SET status=? WHERE id=?",
                         (new_status, appointment_id))
        return self.get_appointment(appointment_id)

    def _close_appointment_with_fee(self, appointment_id, status, fee,
                                    fee_percent):
        with self.store.transaction() as conn:
            appt = _row(conn, "appointments", appointment_id, "appointment")
            if status not in d.APPT_TRANSITIONS[appt["status"]]:
                raise ConflictError(
                    f"Cannot move appointment from {appt['status']} to "
                    f"{status}.")
            deposit = appt["deposit_paid_cents"]
            refund_due = max(0, deposit - fee)
            invoice_id = None
            if fee > 0:
                customer = _row(conn, "customers", appt["customer_id"],
                                "customer")
                applied = min(deposit, fee)
                invoice = self._create_invoice(
                    conn, customer=customer, kind="grooming",
                    lines=[{"kind": "service", "description":
                            f"{status} fee ({fee_percent}%) appointment "
                            f"{appointment_id}", "qty": 1,
                            "unit_price_cents": fee,
                            "discount_percent": 0}],
                    payment_cents=0, deposit_applied_cents=applied,
                    appointment_id=appointment_id, enforce_credit=False,
                    is_cancellation_fee=True)
                invoice_id = invoice["id"]
            conn.execute(
                "UPDATE appointments SET status=?, cancellation_fee_cents=?,"
                "refund_due_cents=?, invoice_id=COALESCE(?,invoice_id) "
                "WHERE id=?",
                (status, fee, refund_due, invoice_id, appointment_id))
            if status == "no_show":
                conn.execute(
                    "UPDATE customers SET no_show_count=no_show_count+1 "
                    "WHERE id=?", (appt["customer_id"],))
        return self.get_appointment(appointment_id)

    def cancel_appointment(self, appointment_id, cancelled_at=None):
        appt = self.get_appointment(appointment_id)
        if appt["status"] == "pending_deposit":
            # Never confirmed (deposit not fully paid): cancelling is
            # free, no fee invoice; any partial deposit is refund due.
            result = self._close_appointment_with_fee(
                appointment_id, "cancelled", 0, 0)
            result["cancellation_fee_percent"] = 0
            return result
        fee, pct, _hours = d.cancellation_fee(
            appt["gross_cents"], appt["starts_at"], cancelled_at)
        result = self._close_appointment_with_fee(
            appointment_id, "cancelled", fee, pct)
        result["cancellation_fee_percent"] = pct
        return result

    def mark_no_show(self, appointment_id):
        appt = self.get_appointment(appointment_id)
        return self._close_appointment_with_fee(
            appointment_id, "no_show", appt["gross_cents"], 100)

    def checkout_appointment(self, appointment_id, payment_cents=None,
                             payment_method="cash",
                             loyalty_points_redeem=0, extra_lines=None):
        """extra_lines: retail [{product_id, qty}] added to the bill."""
        with self.store.transaction() as conn:
            appt = _row(conn, "appointments", d.validate_id(appointment_id),
                        "appointment")
            if appt["status"] != "done":
                raise ConflictError(
                    f"Checkout needs status 'done', got {appt['status']}.")
            if appt["invoice_id"]:
                raise ConflictError("Appointment already invoiced.")
            customer = _row(conn, "customers", appt["customer_id"],
                            "customer")
            lines = []
            for line in conn.execute(
                    "SELECT l.*, s.name FROM appointment_lines l JOIN "
                    "grooming_services s ON s.id=l.service_id WHERE "
                    "l.appointment_id=? ORDER BY l.id", (appointment_id,)):
                line = dict(line)
                lines.append({"kind": "service",
                              "service_id": line["service_id"],
                              "description": line["name"],
                              "qty": line["qty"],
                              "unit_price_cents": line["unit_price_cents"],
                              "discount_percent": appt["discount_percent"]})
            for extra in extra_lines or []:
                pid = d.validate_id(extra.get("product_id"), "product_id")
                qty = d.validate_int(extra.get("qty"), "qty", minimum=1,
                                     maximum=d.MAX_QUANTITY)
                product = _row(conn, "products", pid, "product")
                if not product["active"]:
                    raise ConflictError(
                        f"Product {product['name']} is inactive.")
                allocations = self._consume_fefo(
                    conn, pid, qty, date.today(), "sale",
                    ref_type="appointment", ref_id=appointment_id)
                lines.append({"kind": "product", "product_id": pid,
                              "description": product["name"], "qty": qty,
                              "unit_price_cents": product["price_cents"],
                              "discount_percent":
                                  customer["discount_percent"],
                              "_allocations": allocations})
            invoice = self._create_invoice(
                conn, customer=customer, kind="grooming", lines=lines,
                loyalty_points_redeem=loyalty_points_redeem,
                payment_cents=payment_cents, payment_method=payment_method,
                deposit_applied_cents=appt["deposit_paid_cents"],
                appointment_id=appointment_id)
            conn.execute(
                "UPDATE appointments SET status='checked_out', "
                "invoice_id=?, refund_due_cents=? WHERE id=?",
                (invoice["id"], invoice["deposit_refund_due_cents"],
                 appointment_id))
        result = self.get_appointment(appointment_id)
        result["invoice"] = self.get_invoice(result["invoice_id"])
        return result

    def appointment_reminders(self, within_days=None, on=None):
        days = self._int_setting("reminder_days") if within_days is None \
            else d.validate_int(within_days, "within_days", minimum=0,
                                maximum=365)
        on = d.parse_date(on) if on else date.today()
        until = d.add_days(on, days)
        rows = self.store.query(
            "SELECT a.id FROM appointments a WHERE a.status IN "
            "('pending_deposit','booked') AND date(a.starts_at)>=? AND "
            "date(a.starts_at)<=? ORDER BY a.starts_at",
            (on.isoformat(), until.isoformat()))
        reminders = []
        for row in rows:
            appt = self.get_appointment(row["id"])
            reminders.append({
                "appointment_id": appt["id"], "starts_at": appt["starts_at"],
                "customer_name": appt["customer_name"],
                "customer_phone": appt["customer_phone"],
                "pet_name": appt["pet_name"], "status": appt["status"],
                "deposit_due_cents": max(
                    0, appt["deposit_required_cents"] -
                    appt["deposit_paid_cents"]),
                "vaccination_warning": appt["vaccination_warning"]})
        return reminders

    # ---------- boarding ----------
    def book_boarding(self, pet_id, kennel_id, checkin_date, checkout_date,
                      feeding_notes="", notes=""):
        pet = self.get_pet(pet_id)
        if not pet["active"]:
            raise ConflictError("Pet is inactive.")
        customer = self.get_customer(pet["customer_id"])
        if not customer["active"]:
            raise ConflictError("Customer is inactive.")
        kennel = self._get("kennels", kennel_id, "kennel")
        if not kennel["active"]:
            raise ConflictError("Kennel is inactive.")
        if d.size_index(kennel["size_class"]) < d.size_index(pet["size_class"]):
            raise ConflictError(
                f"Kennel {kennel['name']} is size {kennel['size_class']}, "
                f"pet is {pet['size_class']}.")
        checkin = d.parse_date(checkin_date)
        checkout = d.parse_date(checkout_date)
        if checkin < date.today():
            raise ValidationError("Boarding check-in date is in the past.")
        nights = (checkout - checkin).days
        if nights < 1:
            raise ValidationError("Boarding needs at least one night "
                                  "(checkout after checkin).")
        if nights > 365:
            raise ValidationError("Boarding stay is longer than a year.")
        # Rabies cover must run through the whole stay, not just
        # check-in: gate on the checkout date.
        warning = self._vaccination_gate(pet, checkout)
        discount = customer["discount_percent"]
        gross = d.discount_gross(nights * kennel["nightly_rate_cents"],
                                 discount)
        with self.store.transaction() as conn:
            clash = conn.execute(
                "SELECT id FROM boarding_stays WHERE kennel_id=? AND "
                "status IN ('booked','checked_in') AND checkin_date<? AND "
                "checkout_date>?", (kennel_id, checkout.isoformat(),
                                    checkin.isoformat())).fetchone()
            if clash:
                raise ConflictError(
                    f"Kennel is already booked then (stay {clash[0]}).")
            pet_clash = conn.execute(
                "SELECT id FROM boarding_stays WHERE pet_id=? AND status IN "
                "('booked','checked_in') AND checkin_date<? AND "
                "checkout_date>?", (pet_id, checkout.isoformat(),
                                    checkin.isoformat())).fetchone()
            if pet_clash:
                raise ConflictError(
                    f"Pet already has a boarding stay then ({pet_clash[0]}).")
            cur = conn.execute(
                "INSERT INTO boarding_stays(customer_id,pet_id,kennel_id,"
                "checkin_date,checkout_date,nights,nightly_rate_cents,"
                "gross_cents,discount_percent,feeding_notes,"
                "vaccination_warning,notes) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (customer["id"], pet_id, kennel_id, checkin.isoformat(),
                 checkout.isoformat(), nights,
                 kennel["nightly_rate_cents"], gross, discount,
                 d.validate_text(feeding_notes, "feeding_notes"), warning,
                 d.validate_text(notes, "notes")))
            stay_id = cur.lastrowid
        return self.get_boarding(stay_id)

    def get_boarding(self, stay_id):
        stay = self._get("boarding_stays", stay_id, "boarding stay")
        pet = self._get("pets", stay["pet_id"], "pet")
        stay["pet_name"] = pet["name"]
        kennel = self._get("kennels", stay["kennel_id"], "kennel")
        stay["kennel_name"] = kennel["name"]
        net, vat, gross = d.vat_split(stay["gross_cents"])
        stay.update({"net_cents": net, "vat_cents": vat,
                     "undiscounted_gross_cents":
                         stay["nights"] * stay["nightly_rate_cents"]})
        return stay

    def list_boarding(self, status=None, kennel_id=None, pet_id=None):
        where, params = [], []
        if status:
            where.append("status=?")
            params.append(d.validate_choice(status, "status",
                                            d.STAY_STATUSES))
        for column, value in (("kennel_id", kennel_id), ("pet_id", pet_id)):
            if value is not None:
                where.append(f"{column}=?")
                params.append(d.validate_id(value, column))
        return [self.get_boarding(r["id"]) for r in
                self._list("boarding_stays", " AND ".join(where), params,
                           order="checkin_date")]

    def transition_boarding(self, stay_id, new_status, on=None):
        d.validate_choice(new_status, "status", d.STAY_STATUSES)
        if new_status == "checked_out":
            raise ValidationError("Use checkout_boarding for checkout.")
        with self.store.transaction() as conn:
            stay = _row(conn, "boarding_stays", d.validate_id(stay_id),
                        "boarding stay")
            if new_status not in d.STAY_TRANSITIONS[stay["status"]]:
                raise ConflictError(
                    f"Cannot move boarding stay from {stay['status']} to "
                    f"{new_status}.")
            if new_status == "checked_in":
                checkin_day = d.parse_date(on) if on else date.today()
                booked_in = d.parse_date(stay["checkin_date"])
                booked_out = d.parse_date(stay["checkout_date"])
                if checkin_day < booked_in:
                    raise ConflictError(
                        f"Cannot check in before the booked check-in "
                        f"date {stay['checkin_date']}.")
                if checkin_day > booked_out:
                    raise ConflictError(
                        "Booked stay has already ended "
                        f"({stay['checkout_date']}); book a new stay.")
                pet = _row(conn, "pets", stay["pet_id"], "pet")
                # Cover must run through the booked checkout date.
                self._vaccination_gate(pet, max(booked_out, checkin_day))
                conn.execute(
                    "UPDATE boarding_stays SET status=?, "
                    "actual_checkin_date=? WHERE id=?",
                    (new_status, checkin_day.isoformat(), stay_id))
            else:
                conn.execute(
                    "UPDATE boarding_stays SET status=? WHERE id=?",
                    (new_status, stay_id))
            if new_status == "no_show":
                conn.execute(
                    "UPDATE customers SET no_show_count=no_show_count+1 "
                    "WHERE id=?", (stay["customer_id"],))
        return self.get_boarding(stay_id)

    def checkout_boarding(self, stay_id, payment_cents=None,
                          payment_method="cash", loyalty_points_redeem=0,
                          checkout_on=None):
        """Invoice the ACTUAL nights stayed: actual checkout date
        minus actual check-in date, minimum 1 night. Early pickup
        pays fewer nights, late pickup pays the extra nights."""
        with self.store.transaction() as conn:
            stay = _row(conn, "boarding_stays", d.validate_id(stay_id),
                        "boarding stay")
            if stay["status"] != "checked_in":
                raise ConflictError(
                    f"Boarding checkout needs 'checked_in', got "
                    f"{stay['status']}.")
            if stay["invoice_id"]:
                raise ConflictError("Stay already invoiced.")
            customer = _row(conn, "customers", stay["customer_id"],
                            "customer")
            actual_in = d.parse_date(stay["actual_checkin_date"] or
                                     stay["checkin_date"])
            actual_out = d.parse_date(checkout_on) if checkout_on \
                else date.today()
            if actual_out < actual_in:
                raise ValidationError(
                    "Checkout date is before the check-in date.")
            actual_nights = max(1, (actual_out - actual_in).days)
            discount = stay.get("discount_percent") or 0
            invoice = self._create_invoice(
                conn, customer=customer, kind="boarding",
                lines=[{"kind": "boarding",
                        "description": f"Boarding {actual_nights} "
                                       f"night(s) "
                                       f"{actual_in.isoformat()} to "
                                       f"{actual_out.isoformat()} "
                                       f"(booked {stay['checkin_date']} "
                                       f"to {stay['checkout_date']})",
                        "qty": actual_nights,
                        "unit_price_cents": stay["nightly_rate_cents"],
                        "discount_percent": discount}],
                loyalty_points_redeem=loyalty_points_redeem,
                payment_cents=payment_cents, payment_method=payment_method,
                boarding_stay_id=stay_id)
            gross = d.discount_gross(
                actual_nights * stay["nightly_rate_cents"], discount)
            conn.execute(
                "UPDATE boarding_stays SET status='checked_out', "
                "invoice_id=?, nights=?, gross_cents=?, "
                "actual_checkout_date=? WHERE id=?",
                (invoice["id"], actual_nights, gross,
                 actual_out.isoformat(), stay_id))
        result = self.get_boarding(stay_id)
        result["invoice"] = self.get_invoice(result["invoice_id"])
        return result

    def kennel_occupancy(self, on=None):
        on = d.parse_date(on) if on else date.today()
        kennels = self.list_kennels(active_only=True)
        result = []
        for kennel in kennels:
            stay = self.store.query_one(
                "SELECT id, pet_id FROM boarding_stays WHERE kennel_id=? "
                "AND status IN ('booked','checked_in') AND "
                "checkin_date<=? AND checkout_date>?",
                (kennel["id"], on.isoformat(), on.isoformat()))
            result.append({"kennel_id": kennel["id"],
                           "kennel_name": kennel["name"],
                           "size_class": kennel["size_class"],
                           "occupied": stay is not None,
                           "stay_id": stay["id"] if stay else None,
                           "pet_id": stay["pet_id"] if stay else None})
        return result

    # ---------- demo data / snapshot ----------
    def load_demo_data(self, data):
        """Load the examples/demo-data.json structure. Returns counts."""
        if not isinstance(data, dict):
            raise ValidationError("Demo data must be a JSON object.")
        counts = {}
        suppliers = {}
        for item in data.get("suppliers", []):
            suppliers[item["key"]] = self.add_supplier(
                item["name"], contact_name=item.get("contact_name", ""),
                phone=item.get("phone", ""), email=item.get("email", ""),
                lead_time_days=item.get("lead_time_days", 2))["id"]
        counts["suppliers"] = len(suppliers)
        products = {}
        for item in data.get("products", []):
            product = self.add_product(
                item["name"], sku=item.get("sku", ""),
                category=item.get("category", "other"),
                brand=item.get("brand", ""),
                species=item.get("species", "other"),
                cost_cents=item.get("cost_cents", 0),
                price_cents=item.get("price_cents", 0),
                default_shelf_life_days=item.get(
                    "default_shelf_life_days", 365),
                low_stock_qty=item.get("low_stock_qty", 0),
                supplier_id=suppliers.get(item.get("supplier_key")))
            products[item["key"]] = product["id"]
            if item.get("initial_stock"):
                self.receive_batch(
                    product["id"], item["initial_stock"],
                    expires_on=item.get("initial_expiry"))
        counts["products"] = len(products)
        customers = {}
        for item in data.get("customers", []):
            customers[item["key"]] = self.add_customer(
                item["name"], phone=item.get("phone", ""),
                email=item.get("email", ""),
                discount_percent=item.get("discount_percent", 0),
                credit_limit_cents=item.get("credit_limit_cents", 0),
                payment_terms_days=item.get("payment_terms_days", 0))["id"]
        counts["customers"] = len(customers)
        pets = {}
        for item in data.get("pets", []):
            pet = self.add_pet(
                customers[item["customer_key"]], item["name"],
                species=item.get("species", "dog"),
                breed=item.get("breed", ""), sex=item.get("sex", ""),
                birthdate=item.get("birthdate"),
                weight_grams=item.get("weight_grams", 5000),
                temperament=item.get("temperament", "unknown"),
                allergies=item.get("allergies", ""),
                handling_flags=item.get("handling_flags", ""))
            pets[item["key"]] = pet["id"]
            for vacc in item.get("vaccinations", []):
                self.add_vaccination(pet["id"], vacc.get("kind", "rabies"),
                                     expires_on=vacc["expires_on"],
                                     given_on=vacc.get("given_on"))
        counts["pets"] = len(pets)
        staff = {}
        for item in data.get("staff", []):
            staff[item["key"]] = self.add_staff(
                item["name"], role=item.get("role", "groomer"),
                skills=item.get("skills", []))["id"]
        counts["staff"] = len(staff)
        for item in data.get("stations", []):
            self.add_station(item["name"],
                             max_size_class=item.get("max_size_class", "XL"),
                             kind=item.get("kind", "grooming_table"))
        counts["stations"] = len(data.get("stations", []))
        for item in data.get("kennels", []):
            self.add_kennel(item["name"],
                            size_class=item.get("size_class", "M"),
                            nightly_rate_cents=item.get(
                                "nightly_rate_cents", 0))
        counts["kennels"] = len(data.get("kennels", []))
        services = {}
        for item in data.get("services", []):
            services[item["key"]] = self.add_service(
                item["name"], category=item.get("category", "other"),
                is_addon=item.get("is_addon", False),
                base_minutes=item.get("base_minutes", 60),
                extra_minutes_per_size=item.get(
                    "extra_minutes_per_size", 15),
                price_s_cents=item.get("price_s_cents", 0),
                price_m_cents=item.get("price_m_cents"),
                price_l_cents=item.get("price_l_cents"),
                price_xl_cents=item.get("price_xl_cents"),
                required_skill=item.get("required_skill", ""),
                species=item.get("species", ""))["id"]
        counts["services"] = len(services)
        return counts

    def snapshot(self):
        return {"app": "petdesk-pro", "version": 2,
                "exported_at": d.now_local_iso(),
                "tables": self.store.dump_all()}

    # Enum-like columns validated on snapshot restore, so a tampered
    # or corrupt snapshot cannot smuggle in values the service layer
    # would never write (rabies_policy included via settings below).
    _SNAPSHOT_ENUMS = {
        "products": {"category": d.PRODUCT_CATEGORIES,
                     "species": d.SPECIES},
        "pets": {"species": d.SPECIES, "temperament": d.TEMPERAMENTS,
                 "sex": d.PET_SEXES + ("",)},
        "vaccinations": {"kind": d.VACCINE_KINDS},
        "staff": {"role": d.STAFF_ROLES},
        "shifts": {"status": ("assigned", "cancelled")},
        "stations": {"max_size_class": d.SIZE_CLASSES},
        "grooming_services": {"category": d.SERVICE_CATEGORIES},
        "kennels": {"size_class": d.SIZE_CLASSES},
        "appointments": {"status": d.APPT_STATUSES},
        "boarding_stays": {"status": d.STAY_STATUSES},
        "invoices": {"kind": d.INVOICE_KINDS, "status": d.INVOICE_STATUSES},
        "invoice_lines": {"kind": ("product", "service", "boarding")},
        "payments": {"kind": d.PAYMENT_KINDS, "method": d.PAYMENT_METHODS},
        "purchase_orders": {"status": d.PO_STATUSES},
        "waste_records": {"reason": d.WASTE_REASONS},
        "stock_movements": {"kind": d.MOVEMENT_KINDS},
    }

    def restore_snapshot(self, data):
        if not isinstance(data, dict) or data.get("app") != "petdesk-pro":
            raise ValidationError("Not a PetDesk Pro snapshot.")
        version = data.get("version")
        if version not in (1, 2):
            raise ValidationError(
                f"Unsupported snapshot version: {version!r}.")
        tables = data.get("tables")
        if not isinstance(tables, dict):
            raise ValidationError("Snapshot has no tables object.")
        from .store import TABLES
        # A missing table is an error, never a silent wipe of that
        # table. (Version 1 snapshots predate invoice_line_batches,
        # the one table allowed to be absent there.)
        required = set(TABLES)
        if version == 1:
            required.discard("invoice_line_batches")
        missing = sorted(required - set(tables))
        if missing:
            raise ValidationError(
                f"Snapshot is missing tables: {', '.join(missing)}. "
                "Restore aborted; nothing was changed.")
        unknown = set(tables) - set(TABLES)
        if unknown:
            raise ValidationError(
                f"Snapshot has unknown tables: {', '.join(sorted(unknown))}")
        cleaned = {}
        for table in TABLES:
            rows = tables.get(table, [])
            if not isinstance(rows, list) or \
                    not all(isinstance(r, dict) and r for r in rows):
                raise ValidationError(f"Snapshot table {table} is malformed.")
            cleaned[table] = rows
        # Validate column names against the live schema.
        for table, rows in cleaned.items():
            valid = {r["name"] for r in self.store.query(
                f"PRAGMA table_info({table})")}
            for row in rows:
                bad = set(row) - valid
                if bad:
                    raise ValidationError(
                        f"Snapshot table {table} has unknown columns: "
                        f"{', '.join(sorted(bad))}")
        # Validate settings (rabies_policy and friends) and enums.
        seen_keys = set()
        for row in cleaned["settings"]:
            key = row.get("key")
            if key in seen_keys:
                raise ValidationError(f"Duplicate setting in snapshot: {key}")
            seen_keys.add(key)
            self._validate_setting_value(key, row.get("value"))
        for table, columns in self._SNAPSHOT_ENUMS.items():
            for row in cleaned[table]:
                for column, choices in columns.items():
                    if column in row and row[column] is not None and \
                            row[column] not in choices:
                        raise ValidationError(
                            f"Snapshot table {table} has invalid "
                            f"{column}: {row[column]!r}.")
        import sqlite3
        try:
            self.store.replace_all(cleaned)
        except sqlite3.Error as exc:
            raise ValidationError(
                f"Snapshot could not be restored: {exc}") from None
        return {t: len(r) for t, r in cleaned.items()}
