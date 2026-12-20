"""Service layer for FloristDesk Pro.

All business rules live here. Every mutating method validates its
inputs, runs inside ``Store.transaction()`` (BEGIN IMMEDIATE), and
re-checks stock/capacity/balance state inside that transaction, so a
failed operation leaves no partial writes.

Conventions:
- Money is integer cents, gross of 18% VAT (see domain.py).
- Flower stock is whole stems in dated batches, consumed FEFO
  (first-expired, first-out); expired batches are never consumed.
- Every stem movement is audited in ``stock_movements``.
- Order production (draft/confirmed -> in_production) consumes the
  recipe stems of every arrangement line atomically.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta

from . import domain as d
from .errors import ConflictError, FloristError, NotFoundError, ValidationError
from .store import Store


def _row(store: Store, table: str, row_id, label: str) -> dict:
    d.validate_id(row_id, f"{label}_id")
    row = store.query_one(f"SELECT * FROM {table} WHERE id = ?", (row_id,))
    if row is None:
        raise NotFoundError(f"{label} {row_id} not found.")
    return row


class FloristService:
    def __init__(self, store: Store):
        self.store = store

    # -- internal helpers ---------------------------------------------
    def _insert(self, table: str, values: dict) -> int:
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        try:
            cur = self.store.conn.execute(
                f"INSERT INTO {table} ({cols}) VALUES ({marks})",
                tuple(values.values()))
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"Cannot create {table} record: {exc}") from None
        return cur.lastrowid

    def _update(self, table: str, row_id: int, values: dict) -> None:
        assignments = ", ".join(f"{col} = ?" for col in values)
        try:
            self.store.conn.execute(
                f"UPDATE {table} SET {assignments} WHERE id = ?",
                (*values.values(), row_id))
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"Cannot update {table} record: {exc}") from None

    def _paid_cents(self, entity_type: str, entity_id: int) -> int:
        row = self.store.query_one(
            "SELECT COALESCE(SUM(CASE WHEN kind = 'refund' "
            "THEN -amount_cents ELSE amount_cents END), 0) AS paid "
            "FROM payments WHERE entity_type = ? AND entity_id = ?",
            (entity_type, entity_id))
        return row["paid"]

    def _deposit_paid_cents(self, entity_type: str, entity_id: int) -> int:
        """Payments counting toward a deposit gate.

        Only deposit/regular payments count (net of refunds); a
        cancellation-fee payment must not satisfy a wedding deposit.
        """
        row = self.store.query_one(
            "SELECT COALESCE(SUM(CASE WHEN kind = 'refund' "
            "THEN -amount_cents WHEN kind IN ('deposit', 'payment') "
            "THEN amount_cents ELSE 0 END), 0) AS paid "
            "FROM payments WHERE entity_type = ? AND entity_id = ?",
            (entity_type, entity_id))
        return row["paid"]

    def _invoice_paid_cents(self, invoice: dict) -> int:
        """Effective paid on an invoice.

        Payments recorded on the source order before invoicing carry
        over by linkage (not by copying ledger rows, so the payments
        ledger never double-lists them): the invoice balance already
        reflects money paid on the order.
        """
        paid = self._paid_cents("invoice", invoice["id"])
        if invoice.get("order_id") is not None:
            paid += self._paid_cents("order", invoice["order_id"])
        return paid

    def _open_invoice_for_order(self, order_id):
        return self.store.query_one(
            "SELECT * FROM invoices WHERE order_id = ? "
            "AND status != 'void'", (order_id,))

    # -- settings ------------------------------------------------------
    def set_setting(self, key: str, value: str) -> dict:
        key = d.validate_text(key, "key", required=True, max_length=100)
        value = d.validate_text(value, "value", max_length=1000)
        with self.store.transaction():
            self.store.conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value))
        return {"key": key, "value": value}

    def get_setting(self, key: str, default: str = "") -> str:
        row = self.store.query_one(
            "SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row else default

    def list_settings(self) -> list[dict]:
        return self.store.query("SELECT * FROM settings ORDER BY key")

    # -- suppliers -----------------------------------------------------
    def add_supplier(self, name, *, contact_name="", phone="", email="",
                     lead_time_days=1, notes="") -> dict:
        values = {
            "name": d.validate_name(name),
            "contact_name": d.validate_text(contact_name, "contact_name",
                                            max_length=200),
            "phone": d.validate_phone(phone),
            "email": d.validate_email(email),
            "lead_time_days": d.validate_int(lead_time_days, "lead_time_days",
                                             minimum=0, maximum=365),
            "notes": d.validate_text(notes, "notes"),
        }
        with self.store.transaction():
            supplier_id = self._insert("suppliers", values)
        return self.get_supplier(supplier_id)

    def get_supplier(self, supplier_id) -> dict:
        return _row(self.store, "suppliers", supplier_id, "supplier")

    def list_suppliers(self, *, active_only=False) -> list[dict]:
        sql = "SELECT * FROM suppliers"
        if active_only:
            sql += " WHERE active = 1"
        return self.store.query(sql + " ORDER BY name")

    def deactivate_supplier(self, supplier_id) -> dict:
        with self.store.transaction():
            self.get_supplier(supplier_id)
            self._update("suppliers", supplier_id, {"active": 0})
        return self.get_supplier(supplier_id)

    # -- varieties & batches -------------------------------------------
    def add_variety(self, name, *, color="", stem_cost_cents=0,
                    default_shelf_life_days=7, low_stock_stems=0,
                    supplier_id=None, notes="") -> dict:
        values = {
            "name": d.validate_name(name),
            "color": d.validate_text(color, "color", max_length=100),
            "stem_cost_cents": d.validate_cents(stem_cost_cents,
                                                "stem_cost_cents"),
            "default_shelf_life_days": d.validate_int(
                default_shelf_life_days, "default_shelf_life_days",
                minimum=0, maximum=3650),
            "low_stock_stems": d.validate_int(low_stock_stems,
                                              "low_stock_stems", minimum=0,
                                              maximum=d.MAX_QUANTITY),
            "supplier_id": supplier_id,
            "notes": d.validate_text(notes, "notes"),
        }
        with self.store.transaction():
            if supplier_id is not None:
                self.get_supplier(supplier_id)
            variety_id = self._insert("varieties", values)
        return self.get_variety(variety_id)

    def get_variety(self, variety_id) -> dict:
        row = _row(self.store, "varieties", variety_id, "variety")
        row["stock_stems"] = self.stock_stems(variety_id)
        row["usable_stems"] = self.usable_stems(variety_id)
        return row

    def list_varieties(self, *, active_only=False) -> list[dict]:
        sql = "SELECT * FROM varieties"
        if active_only:
            sql += " WHERE active = 1"
        rows = self.store.query(sql + " ORDER BY name, color")
        for row in rows:
            row["stock_stems"] = self.stock_stems(row["id"])
            row["usable_stems"] = self.usable_stems(row["id"])
        return rows

    def update_variety(self, variety_id, **fields) -> dict:
        allowed = {"stem_cost_cents", "low_stock_stems",
                   "default_shelf_life_days", "notes", "color"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Cannot update variety fields: {', '.join(sorted(unknown))}.")
        values = {}
        if "stem_cost_cents" in fields:
            values["stem_cost_cents"] = d.validate_cents(
                fields["stem_cost_cents"], "stem_cost_cents")
        if "low_stock_stems" in fields:
            values["low_stock_stems"] = d.validate_int(
                fields["low_stock_stems"], "low_stock_stems", minimum=0,
                maximum=d.MAX_QUANTITY)
        if "default_shelf_life_days" in fields:
            values["default_shelf_life_days"] = d.validate_int(
                fields["default_shelf_life_days"],
                "default_shelf_life_days", minimum=0, maximum=3650)
        if "notes" in fields:
            values["notes"] = d.validate_text(fields["notes"], "notes")
        if "color" in fields:
            values["color"] = d.validate_text(fields["color"], "color",
                                              max_length=100)
        if not values:
            raise ValidationError("No variety fields to update.")
        with self.store.transaction():
            self.get_variety(variety_id)
            self._update("varieties", variety_id, values)
        return self.get_variety(variety_id)

    def deactivate_variety(self, variety_id) -> dict:
        with self.store.transaction():
            self.get_variety(variety_id)
            self._update("varieties", variety_id, {"active": 0})
        return self.get_variety(variety_id)

    def stock_stems(self, variety_id, *, on=None) -> int:
        """All stems remaining in batches (including expired)."""
        row = self.store.query_one(
            "SELECT COALESCE(SUM(qty_remaining), 0) AS total "
            "FROM flower_batches WHERE variety_id = ?", (variety_id,))
        return row["total"]

    def usable_stems(self, variety_id, *, on=None) -> int:
        """Stems usable as of ``on`` (default today).

        A batch counts only once received (received_on <= on) and
        while unexpired (expires_on >= on); future-dated receipts
        are not usable today.
        """
        day = d.parse_date(on) if on is not None else date.today()
        row = self.store.query_one(
            "SELECT COALESCE(SUM(qty_remaining), 0) AS total "
            "FROM flower_batches WHERE variety_id = ? "
            "AND received_on <= ? AND expires_on >= ?",
            (variety_id, day.isoformat(), day.isoformat()))
        return row["total"]

    def _record_movement(self, variety_id, batch_id, delta, kind,
                         reason="", ref_type="", ref_id=None) -> None:
        balance = self.stock_stems(variety_id)
        self._insert("stock_movements", {
            "variety_id": variety_id, "batch_id": batch_id,
            "delta_stems": delta, "balance_after_stems": balance,
            "kind": kind, "reason": reason, "ref_type": ref_type,
            "ref_id": ref_id,
        })

    def receive_batch(self, variety_id, stems, *, received_on=None,
                      shelf_life_days=None, unit_cost_cents=None,
                      supplier_id=None, notes="",
                      purchase_order_id=None) -> dict:
        """Receive stems into a new dated batch (audited receipt)."""
        d.validate_int(stems, "stems", minimum=1, maximum=d.MAX_QUANTITY)
        received = (d.parse_date(received_on) if received_on is not None
                    else date.today())
        with self.store.transaction():
            variety = _row(self.store, "varieties", variety_id, "variety")
            shelf = (variety["default_shelf_life_days"]
                     if shelf_life_days is None else d.validate_int(
                         shelf_life_days, "shelf_life_days", minimum=0,
                         maximum=3650))
            cost = (variety["stem_cost_cents"] if unit_cost_cents is None
                    else d.validate_cents(unit_cost_cents, "unit_cost_cents"))
            supplier = supplier_id if supplier_id is not None \
                else variety["supplier_id"]
            if supplier is not None:
                self.get_supplier(supplier)
            batch_id = self._insert("flower_batches", {
                "variety_id": variety_id, "qty_received": stems,
                "qty_remaining": stems,
                "received_on": received.isoformat(),
                "shelf_life_days": shelf,
                "expires_on": d.expiry_date(received, shelf).isoformat(),
                "unit_cost_cents": cost, "supplier_id": supplier,
                "purchase_order_id": purchase_order_id,
                "notes": d.validate_text(notes, "notes"),
            })
            self._record_movement(variety_id, batch_id, stems, "receipt",
                                  reason="batch received",
                                  ref_type="flower_batch", ref_id=batch_id)
        return self.get_batch(batch_id)

    def get_batch(self, batch_id) -> dict:
        return _row(self.store, "flower_batches", batch_id, "flower_batch")

    def list_batches(self, *, variety_id=None, include_empty=False,
                     expiring_within_days=None, on=None) -> list[dict]:
        day = d.parse_date(on) if on is not None else date.today()
        sql = ("SELECT b.*, v.name AS variety_name, v.color AS variety_color "
               "FROM flower_batches b JOIN varieties v ON v.id = b.variety_id "
               "WHERE 1 = 1")
        params: list = []
        if variety_id is not None:
            d.validate_id(variety_id, "variety_id")
            sql += " AND b.variety_id = ?"
            params.append(variety_id)
        if not include_empty:
            sql += " AND b.qty_remaining > 0"
        if expiring_within_days is not None:
            d.validate_int(expiring_within_days, "expiring_within_days",
                           minimum=0, maximum=3650)
            sql += " AND b.expires_on BETWEEN ? AND ?"
            params += [day.isoformat(),
                       d.add_days(day, expiring_within_days).isoformat()]
        rows = self.store.query(
            sql + " ORDER BY b.expires_on, b.received_on, b.id", params)
        for row in rows:
            row["expired"] = row["expires_on"] < day.isoformat()
            row["not_yet_received"] = row["received_on"] > day.isoformat()
            row["days_left"] = (d.parse_date(row["expires_on"]) - day).days
        return rows

    def _consume_fefo(self, variety_id, stems, *, on, kind, reason,
                      ref_type="", ref_id=None) -> list[dict]:
        """Consume stems FEFO inside the current transaction.

        Raises ConflictError without touching anything when usable
        (unexpired) stock is insufficient. Returns allocations.
        """
        day = d.parse_date(on)
        batches = self.store.query(
            "SELECT * FROM flower_batches WHERE variety_id = ? "
            "AND qty_remaining > 0 AND received_on <= ? "
            "AND expires_on >= ? "
            "ORDER BY expires_on, received_on, id",
            (variety_id, day.isoformat(), day.isoformat()))
        available = sum(b["qty_remaining"] for b in batches)
        if available < stems:
            variety = _row(self.store, "varieties", variety_id, "variety")
            raise ConflictError(
                f"Insufficient usable stock of {variety['name']}"
                f"{' ' + variety['color'] if variety['color'] else ''}: "
                f"need {stems} stems, have {available} unexpired.")
        allocations = []
        remaining = stems
        for batch in batches:
            if remaining == 0:
                break
            take = min(batch["qty_remaining"], remaining)
            self._update("flower_batches", batch["id"],
                         {"qty_remaining": batch["qty_remaining"] - take})
            self._record_movement(variety_id, batch["id"], -take, kind,
                                  reason=reason, ref_type=ref_type,
                                  ref_id=ref_id)
            allocations.append({"batch_id": batch["id"], "stems": take,
                                "expires_on": batch["expires_on"]})
            remaining -= take
        return allocations

    def consume_stems(self, variety_id, stems, *, on=None,
                      reason="manual consumption") -> dict:
        """Manually consume stems FEFO (audited)."""
        d.validate_int(stems, "stems", minimum=1, maximum=d.MAX_QUANTITY)
        day = d.parse_date(on) if on is not None else date.today()
        with self.store.transaction():
            _row(self.store, "varieties", variety_id, "variety")
            allocations = self._consume_fefo(
                variety_id, stems, on=day, kind="adjustment",
                reason=d.validate_text(reason, "reason"))
        return {"variety_id": variety_id, "stems": stems,
                "allocations": allocations,
                "stock_stems": self.stock_stems(variety_id)}

    def adjust_batch(self, batch_id, delta_stems, *, reason="count") -> dict:
        """Correct one batch by a signed delta (audited, never negative)."""
        d.validate_int(delta_stems, "delta_stems",
                       minimum=-d.MAX_QUANTITY, maximum=d.MAX_QUANTITY)
        if delta_stems == 0:
            raise ValidationError("delta_stems must not be zero.")
        with self.store.transaction():
            batch = self.get_batch(batch_id)
            new_qty = batch["qty_remaining"] + delta_stems
            if new_qty < 0:
                raise ConflictError(
                    f"Batch {batch_id} holds {batch['qty_remaining']} stems; "
                    f"cannot adjust by {delta_stems}.")
            self._update("flower_batches", batch_id,
                         {"qty_remaining": new_qty})
            self._record_movement(batch["variety_id"], batch_id, delta_stems,
                                  "adjustment",
                                  reason=d.validate_text(reason, "reason"),
                                  ref_type="flower_batch", ref_id=batch_id)
        return self.get_batch(batch_id)

    def record_waste(self, variety_id, stems, *, reason="unsold",
                     batch_id=None, recorded_on=None, notes="") -> dict:
        """Record shrinkage/waste, FEFO unless a batch is named.

        Waste may come from expired batches (that is the usual case),
        so the FEFO path here includes expired stock, oldest first.
        """
        d.validate_int(stems, "stems", minimum=1, maximum=d.MAX_QUANTITY)
        reason = d.validate_choice(reason, "reason", d.WASTE_REASONS)
        day = (d.parse_date(recorded_on) if recorded_on is not None
               else date.today())
        with self.store.transaction():
            _row(self.store, "varieties", variety_id, "variety")
            if batch_id is not None:
                batch = self.get_batch(batch_id)
                if batch["variety_id"] != variety_id:
                    raise ValidationError(
                        "batch_id belongs to a different variety.")
                if batch["qty_remaining"] < stems:
                    raise ConflictError(
                        f"Batch {batch_id} holds {batch['qty_remaining']} "
                        f"stems; cannot waste {stems}.")
                batches = [batch]
            else:
                batches = self.store.query(
                    "SELECT * FROM flower_batches WHERE variety_id = ? "
                    "AND qty_remaining > 0 AND received_on <= ? "
                    "ORDER BY expires_on, received_on, id",
                    (variety_id, day.isoformat()))
                available = sum(b["qty_remaining"] for b in batches)
                if available < stems:
                    raise ConflictError(
                        f"Cannot waste {stems} stems; only {available} "
                        "in stock.")
            remaining = stems
            cost = 0
            used_batch = None
            for batch in batches:
                if remaining == 0:
                    break
                take = min(batch["qty_remaining"], remaining)
                self._update("flower_batches", batch["id"],
                             {"qty_remaining": batch["qty_remaining"] - take})
                self._record_movement(
                    variety_id, batch["id"], -take,
                    "expiry" if reason == "expired" else "waste",
                    reason=reason, ref_type="waste")
                cost += take * batch["unit_cost_cents"]
                used_batch = batch["id"] if len(batches) == 1 else None
                remaining -= take
            waste_id = self._insert("waste_records", {
                "variety_id": variety_id, "batch_id": used_batch,
                "stems": stems, "reason": reason, "cost_cents": cost,
                "recorded_on": day.isoformat(),
                "notes": d.validate_text(notes, "notes"),
            })
        return _row(self.store, "waste_records", waste_id, "waste_record")

    def list_waste(self, *, since=None, until=None) -> list[dict]:
        sql = ("SELECT w.*, v.name AS variety_name FROM waste_records w "
               "JOIN varieties v ON v.id = w.variety_id WHERE 1 = 1")
        params: list = []
        if since is not None:
            sql += " AND w.recorded_on >= ?"
            params.append(d.parse_date(since).isoformat())
        if until is not None:
            sql += " AND w.recorded_on <= ?"
            params.append(d.parse_date(until).isoformat())
        return self.store.query(sql + " ORDER BY w.recorded_on, w.id", params)

    def list_movements(self, *, variety_id=None, limit=200) -> list[dict]:
        d.validate_int(limit, "limit", minimum=1, maximum=10000)
        sql = ("SELECT m.*, v.name AS variety_name FROM stock_movements m "
               "JOIN varieties v ON v.id = m.variety_id WHERE 1 = 1")
        params: list = []
        if variety_id is not None:
            sql += " AND m.variety_id = ?"
            params.append(d.validate_id(variety_id, "variety_id"))
        params.append(limit)
        return self.store.query(sql + " ORDER BY m.id DESC LIMIT ?", params)

    def stock_alerts(self, *, expiring_within_days=2, on=None) -> dict:
        """Low-stock varieties plus expiring-soon and expired batches."""
        day = d.parse_date(on) if on is not None else date.today()
        d.validate_int(expiring_within_days, "expiring_within_days",
                       minimum=0, maximum=3650)
        low = []
        for variety in self.list_varieties(active_only=True):
            # A threshold of 0 means "no low-stock alert configured";
            # it must not fire just because stock is also 0.
            if variety["low_stock_stems"] > 0 and \
                    variety["usable_stems"] <= variety["low_stock_stems"]:
                low.append({
                    "variety_id": variety["id"], "name": variety["name"],
                    "color": variety["color"],
                    "usable_stems": variety["usable_stems"],
                    "low_stock_stems": variety["low_stock_stems"],
                })
        expiring = [b for b in self.list_batches(
            expiring_within_days=expiring_within_days, on=day)]
        expired = [b for b in self.list_batches(on=day) if b["expired"]]
        for batch in expiring + expired:
            batch["value_at_risk_cents"] = (
                batch["qty_remaining"] * batch["unit_cost_cents"])
        return {"on": day.isoformat(), "low_stock": low,
                "expiring_soon": expiring, "expired": expired}

    # -- purchase orders ------------------------------------------------
    def create_purchase_order(self, supplier_id, lines, *, ordered_on=None,
                              expected_on=None, notes="") -> dict:
        """``lines``: [{variety_id, stems, unit_cost_cents?,
        shelf_life_days?}]."""
        if not lines:
            raise ValidationError("A purchase order needs at least one line.")
        ordered = (d.parse_date(ordered_on) if ordered_on is not None
                   else date.today())
        expected = (d.parse_date(expected_on).isoformat()
                    if expected_on is not None else None)
        with self.store.transaction():
            self.get_supplier(supplier_id)
            po_id = self._insert("purchase_orders", {
                "supplier_id": supplier_id, "status": "draft",
                "ordered_on": ordered.isoformat(), "expected_on": expected,
                "notes": d.validate_text(notes, "notes"),
            })
            seen = set()
            total = 0
            for line in lines:
                if not isinstance(line, dict):
                    raise ValidationError("Each PO line must be an object.")
                variety = _row(self.store, "varieties",
                               line.get("variety_id"), "variety")
                if variety["id"] in seen:
                    raise ValidationError(
                        "Duplicate variety on one purchase order; "
                        "combine the stems into one line.")
                seen.add(variety["id"])
                stems = d.validate_int(line.get("stems"), "stems", minimum=1,
                                       maximum=d.MAX_QUANTITY)
                cost = (variety["stem_cost_cents"]
                        if line.get("unit_cost_cents") is None
                        else d.validate_cents(line["unit_cost_cents"],
                                              "unit_cost_cents"))
                shelf = line.get("shelf_life_days")
                if shelf is not None:
                    shelf = d.validate_int(shelf, "shelf_life_days",
                                           minimum=0, maximum=3650)
                total += stems * cost
                self._insert("purchase_order_lines", {
                    "purchase_order_id": po_id, "variety_id": variety["id"],
                    "stems_ordered": stems, "unit_cost_cents": cost,
                    "shelf_life_days": shelf,
                })
            if total > d.MAX_CENTS:
                raise ValidationError("Purchase order total is too large.")
            self._update("purchase_orders", po_id,
                         {"total_cost_cents": total})
        return self.get_purchase_order(po_id)

    def get_purchase_order(self, po_id) -> dict:
        row = _row(self.store, "purchase_orders", po_id, "purchase_order")
        row["lines"] = self.store.query(
            "SELECT l.*, v.name AS variety_name, v.color AS variety_color "
            "FROM purchase_order_lines l JOIN varieties v "
            "ON v.id = l.variety_id WHERE l.purchase_order_id = ? "
            "ORDER BY l.id", (po_id,))
        return row

    def list_purchase_orders(self, *, status=None) -> list[dict]:
        sql = "SELECT * FROM purchase_orders WHERE 1 = 1"
        params: list = []
        if status is not None:
            sql += " AND status = ?"
            params.append(d.validate_choice(status, "status", d.PO_STATUSES))
        return self.store.query(sql + " ORDER BY id DESC", params)

    def mark_purchase_order_ordered(self, po_id) -> dict:
        with self.store.transaction():
            po = self.get_purchase_order(po_id)
            if po["status"] != "draft":
                raise ConflictError(
                    f"Purchase order {po_id} is {po['status']}, not draft.")
            self._update("purchase_orders", po_id, {"status": "ordered"})
        return self.get_purchase_order(po_id)

    def cancel_purchase_order(self, po_id) -> dict:
        with self.store.transaction():
            po = self.get_purchase_order(po_id)
            if po["status"] in ("received", "cancelled"):
                raise ConflictError(
                    f"Purchase order {po_id} is {po['status']} and cannot "
                    "be cancelled.")
            if any(line["stems_received"] for line in po["lines"]):
                raise ConflictError(
                    "Purchase order already has received stems; "
                    "it cannot be cancelled.")
            self._update("purchase_orders", po_id, {"status": "cancelled"})
        return self.get_purchase_order(po_id)

    def receive_purchase_order(self, po_id, receipts=None, *,
                               received_on=None) -> dict:
        """Receive stems, creating dated batches.

        ``receipts`` maps variety_id -> stems received now; omitted
        means receive everything outstanding. Partial receipts move
        the PO to ``partially_received``.
        """
        received = (d.parse_date(received_on) if received_on is not None
                    else date.today())
        with self.store.transaction():
            po = self.get_purchase_order(po_id)
            if po["status"] in ("received", "cancelled"):
                raise ConflictError(
                    f"Purchase order {po_id} is {po['status']} and cannot "
                    "be received.")
            plan = {}
            if receipts is None:
                for line in po["lines"]:
                    outstanding = (line["stems_ordered"]
                                   - line["stems_received"])
                    if outstanding:
                        plan[line["variety_id"]] = outstanding
            else:
                if not isinstance(receipts, dict) or not receipts:
                    raise ValidationError(
                        "receipts must map variety_id to stems.")
                for variety_id, stems in receipts.items():
                    plan[d.validate_id(
                        int(variety_id) if str(variety_id).isdigit()
                        else variety_id, "variety_id")] = d.validate_int(
                            stems, "stems", minimum=1,
                            maximum=d.MAX_QUANTITY)
            if not plan:
                raise ConflictError("Nothing outstanding to receive.")
            by_variety = {line["variety_id"]: line for line in po["lines"]}
            created = []
            for variety_id, stems in plan.items():
                line = by_variety.get(variety_id)
                if line is None:
                    raise ValidationError(
                        f"Variety {variety_id} is not on purchase order "
                        f"{po_id}.")
                outstanding = line["stems_ordered"] - line["stems_received"]
                if stems > outstanding:
                    raise ConflictError(
                        f"Cannot receive {stems} stems of variety "
                        f"{variety_id}; only {outstanding} outstanding.")
                batch = self.receive_batch(
                    variety_id, stems, received_on=received,
                    shelf_life_days=line["shelf_life_days"],
                    unit_cost_cents=line["unit_cost_cents"],
                    supplier_id=po["supplier_id"], purchase_order_id=po_id)
                created.append(batch["id"])
                self._update("purchase_order_lines", line["id"], {
                    "stems_received": line["stems_received"] + stems})
            refreshed = self.get_purchase_order(po_id)
            done = all(line["stems_received"] >= line["stems_ordered"]
                       for line in refreshed["lines"])
            self._update("purchase_orders", po_id, {
                "status": "received" if done else "partially_received"})
        result = self.get_purchase_order(po_id)
        result["created_batch_ids"] = created
        return result

    # -- addons & arrangements ------------------------------------------
    def add_addon(self, name, *, kind="other", cost_cents=0,
                  price_cents=0) -> dict:
        values = {
            "name": d.validate_name(name),
            "kind": d.validate_choice(kind, "kind", d.ADDON_KINDS),
            "cost_cents": d.validate_cents(cost_cents, "cost_cents"),
            "price_cents": d.validate_cents(price_cents, "price_cents"),
        }
        with self.store.transaction():
            addon_id = self._insert("addons", values)
        return _row(self.store, "addons", addon_id, "addon")

    def get_addon(self, addon_id) -> dict:
        return _row(self.store, "addons", addon_id, "addon")

    def list_addons(self, *, active_only=False) -> list[dict]:
        sql = "SELECT * FROM addons"
        if active_only:
            sql += " WHERE active = 1"
        return self.store.query(sql + " ORDER BY name")

    def deactivate_addon(self, addon_id) -> dict:
        with self.store.transaction():
            _row(self.store, "addons", addon_id, "addon")
            self._update("addons", addon_id, {"active": 0})
        return _row(self.store, "addons", addon_id, "addon")

    def add_arrangement(self, name, *, category="bouquet", description="",
                        price_cents=0, prep_minutes=30) -> dict:
        values = {
            "name": d.validate_name(name),
            "category": d.validate_choice(category, "category",
                                          d.ARRANGEMENT_CATEGORIES),
            "description": d.validate_text(description, "description"),
            "price_cents": d.validate_cents(price_cents, "price_cents"),
            "prep_minutes": d.validate_int(prep_minutes, "prep_minutes",
                                           minimum=0, maximum=100000),
        }
        with self.store.transaction():
            arrangement_id = self._insert("arrangements", values)
        return self.get_arrangement(arrangement_id)

    def _arrangement_costs(self, arrangement_id) -> tuple[int, list, list]:
        stems = self.store.query(
            "SELECT r.variety_id, r.stems, v.name AS variety_name, "
            "v.color AS variety_color, v.stem_cost_cents "
            "FROM recipe_lines r JOIN varieties v ON v.id = r.variety_id "
            "WHERE r.arrangement_id = ? ORDER BY v.name", (arrangement_id,))
        addons = self.store.query(
            "SELECT a.addon_id, a.qty, ad.name AS addon_name, ad.kind, "
            "ad.cost_cents, ad.price_cents FROM arrangement_addons a "
            "JOIN addons ad ON ad.id = a.addon_id "
            "WHERE a.arrangement_id = ? ORDER BY ad.name", (arrangement_id,))
        cost = d.arrangement_cost_cents(
            [(s["stems"], s["stem_cost_cents"]) for s in stems],
            [(a["qty"], a["cost_cents"]) for a in addons])
        return cost, stems, addons

    def get_arrangement(self, arrangement_id) -> dict:
        row = _row(self.store, "arrangements", arrangement_id, "arrangement")
        cost, stems, addons = self._arrangement_costs(arrangement_id)
        # Addons are charged: the effective unit price of an
        # arrangement is its base price plus qty * addon price for
        # every configured addon. Order/sale/quote lines default to
        # this effective price (an explicit unit_price_cents on a
        # line overrides the whole unit price, addons included).
        addon_price = sum(a["qty"] * a["price_cents"] for a in addons)
        effective = row["price_cents"] + addon_price
        net, vat, gross = d.vat_split(effective)
        row.update({
            "recipe": stems, "addons": addons, "cost_cents": cost,
            "addon_price_cents": addon_price,
            "effective_price_cents": effective,
            "net_price_cents": net, "vat_cents": vat,
            "margin_cents": net - cost,
            "margin_percent_x100": d.margin_percent_x100(cost, effective),
            "markup_percent_x100": d.markup_percent_x100(cost, effective),
        })
        return row

    def list_arrangements(self, *, active_only=False,
                          category=None) -> list[dict]:
        sql = "SELECT id FROM arrangements WHERE 1 = 1"
        params: list = []
        if active_only:
            sql += " AND active = 1"
        if category is not None:
            sql += " AND category = ?"
            params.append(d.validate_choice(
                category, "category", d.ARRANGEMENT_CATEGORIES))
        return [self.get_arrangement(row["id"])
                for row in self.store.query(sql + " ORDER BY name", params)]

    def update_arrangement_price(self, arrangement_id, price_cents) -> dict:
        price = d.validate_cents(price_cents, "price_cents")
        with self.store.transaction():
            _row(self.store, "arrangements", arrangement_id, "arrangement")
            self._update("arrangements", arrangement_id,
                         {"price_cents": price})
        return self.get_arrangement(arrangement_id)

    def deactivate_arrangement(self, arrangement_id) -> dict:
        with self.store.transaction():
            _row(self.store, "arrangements", arrangement_id, "arrangement")
            self._update("arrangements", arrangement_id, {"active": 0})
        return self.get_arrangement(arrangement_id)

    def set_recipe_line(self, arrangement_id, variety_id, stems) -> dict:
        """Set (or with stems=0 remove) one recipe stem line."""
        d.validate_int(stems, "stems", minimum=0, maximum=d.MAX_QUANTITY)
        with self.store.transaction():
            _row(self.store, "arrangements", arrangement_id, "arrangement")
            _row(self.store, "varieties", variety_id, "variety")
            if stems == 0:
                self.store.conn.execute(
                    "DELETE FROM recipe_lines WHERE arrangement_id = ? "
                    "AND variety_id = ?", (arrangement_id, variety_id))
            else:
                self.store.conn.execute(
                    "INSERT INTO recipe_lines(arrangement_id, variety_id, "
                    "stems) VALUES(?, ?, ?) ON CONFLICT(arrangement_id, "
                    "variety_id) DO UPDATE SET stems = excluded.stems",
                    (arrangement_id, variety_id, stems))
        return self.get_arrangement(arrangement_id)

    def set_arrangement_addon(self, arrangement_id, addon_id, qty=1) -> dict:
        d.validate_int(qty, "qty", minimum=0, maximum=d.MAX_QUANTITY)
        with self.store.transaction():
            _row(self.store, "arrangements", arrangement_id, "arrangement")
            addon = _row(self.store, "addons", addon_id, "addon")
            if qty and not addon["active"]:
                raise ConflictError(
                    f"Addon {addon_id} ({addon['name']}) is inactive.")
            if qty == 0:
                self.store.conn.execute(
                    "DELETE FROM arrangement_addons WHERE "
                    "arrangement_id = ? AND addon_id = ?",
                    (arrangement_id, addon_id))
            else:
                self.store.conn.execute(
                    "INSERT INTO arrangement_addons(arrangement_id, "
                    "addon_id, qty) VALUES(?, ?, ?) "
                    "ON CONFLICT(arrangement_id, addon_id) "
                    "DO UPDATE SET qty = excluded.qty",
                    (arrangement_id, addon_id, qty))
        return self.get_arrangement(arrangement_id)

    def arrangement_availability(self, arrangement_id, *, on=None) -> dict:
        """How many of this arrangement current usable stock can make."""
        day = d.parse_date(on) if on is not None else date.today()
        arrangement = self.get_arrangement(arrangement_id)
        limiting = []
        makeable = None
        for line in arrangement["recipe"]:
            usable = self.usable_stems(line["variety_id"], on=day)
            can = usable // line["stems"] if line["stems"] else 0
            limiting.append({
                "variety_id": line["variety_id"],
                "variety_name": line["variety_name"],
                "stems_per_arrangement": line["stems"],
                "usable_stems": usable, "makeable": can})
            makeable = can if makeable is None else min(makeable, can)
        return {"arrangement_id": arrangement_id,
                "makeable": makeable if makeable is not None else 0,
                "has_recipe": bool(arrangement["recipe"]),
                "lines": limiting}

    # -- customers & occasions ------------------------------------------
    def add_customer(self, name, *, kind="retail", phone="", email="",
                     address="", discount_percent=0, credit_limit_cents=0,
                     payment_terms_days=30, notes="") -> dict:
        kind = d.validate_choice(kind, "kind", d.CUSTOMER_KINDS)
        credit = d.validate_cents(credit_limit_cents, "credit_limit_cents")
        if kind == "retail" and credit:
            raise ValidationError(
                "Credit limits apply to corporate accounts; "
                "retail customers pay on purchase.")
        values = {
            "name": d.validate_name(name), "kind": kind,
            "phone": d.validate_phone(phone),
            "email": d.validate_email(email),
            "address": d.validate_text(address, "address", max_length=500),
            "discount_percent": d.validate_int(
                discount_percent, "discount_percent", minimum=0, maximum=100),
            "credit_limit_cents": credit,
            "payment_terms_days": d.validate_int(
                payment_terms_days, "payment_terms_days", minimum=0,
                maximum=365),
            "notes": d.validate_text(notes, "notes"),
        }
        with self.store.transaction():
            self._check_phone_unique(values["phone"])
            customer_id = self._insert("customers", values)
        return self.get_customer(customer_id)

    def _check_phone_unique(self, phone, *, exclude_id=None) -> None:
        if not phone:
            return
        wanted = d.normalize_phone(phone)
        for other in self.store.query(
                "SELECT id, phone FROM customers WHERE phone != ''"):
            if exclude_id is not None and other["id"] == exclude_id:
                continue
            if d.normalize_phone(other["phone"]) == wanted:
                raise ConflictError(
                    "A customer with this phone number already exists.")

    def get_customer(self, customer_id) -> dict:
        row = _row(self.store, "customers", customer_id, "customer")
        row["outstanding_cents"] = self.customer_outstanding_cents(customer_id)
        return row

    def list_customers(self, *, kind=None, active_only=False) -> list[dict]:
        sql = "SELECT id FROM customers WHERE 1 = 1"
        params: list = []
        if kind is not None:
            sql += " AND kind = ?"
            params.append(d.validate_choice(kind, "kind", d.CUSTOMER_KINDS))
        if active_only:
            sql += " AND active = 1"
        return [self.get_customer(row["id"])
                for row in self.store.query(sql + " ORDER BY name", params)]

    def update_customer(self, customer_id, **fields) -> dict:
        allowed = {"phone", "email", "address", "discount_percent",
                   "credit_limit_cents", "payment_terms_days", "notes"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Cannot update customer fields: {', '.join(sorted(unknown))}.")
        values = {}
        if "phone" in fields:
            values["phone"] = d.validate_phone(fields["phone"])
        if "email" in fields:
            values["email"] = d.validate_email(fields["email"])
        if "address" in fields:
            values["address"] = d.validate_text(fields["address"], "address",
                                                max_length=500)
        if "discount_percent" in fields:
            values["discount_percent"] = d.validate_int(
                fields["discount_percent"], "discount_percent", minimum=0,
                maximum=100)
        if "credit_limit_cents" in fields:
            values["credit_limit_cents"] = d.validate_cents(
                fields["credit_limit_cents"], "credit_limit_cents")
        if "payment_terms_days" in fields:
            values["payment_terms_days"] = d.validate_int(
                fields["payment_terms_days"], "payment_terms_days",
                minimum=0, maximum=365)
        if "notes" in fields:
            values["notes"] = d.validate_text(fields["notes"], "notes")
        if not values:
            raise ValidationError("No customer fields to update.")
        with self.store.transaction():
            customer = _row(self.store, "customers", customer_id, "customer")
            if customer["kind"] == "retail" and values.get(
                    "credit_limit_cents"):
                raise ValidationError(
                    "Credit limits apply to corporate accounts only.")
            if "phone" in values:
                self._check_phone_unique(values["phone"],
                                         exclude_id=customer_id)
            self._update("customers", customer_id, values)
        return self.get_customer(customer_id)

    def deactivate_customer(self, customer_id) -> dict:
        with self.store.transaction():
            _row(self.store, "customers", customer_id, "customer")
            self._update("customers", customer_id, {"active": 0})
        return self.get_customer(customer_id)

    def customer_outstanding_cents(self, customer_id, *,
                                   exclude_order_id=None) -> int:
        """Unpaid balance owed by a customer, counted exactly once.

        Includes: open invoices (net of payments carried from their
        source order), live (non-draft, non-cancelled) orders not yet
        invoiced, unpaid cancellation fees on cancelled orders not
        invoiced, and unpaid completed POS sales. An invoiced order
        is counted via its invoice only, never twice.
        ``exclude_order_id`` omits one order (used when invoicing
        that order, so its balance is not counted both as existing
        outstanding and as the new invoice).
        """
        total = 0
        for invoice in self.store.query(
                "SELECT * FROM invoices WHERE customer_id = ? "
                "AND status = 'open'", (customer_id,)):
            total += max(0, invoice["gross_cents"]
                         - self._invoice_paid_cents(invoice))
        for order in self.store.query(
                "SELECT * FROM orders WHERE customer_id = ? "
                "AND status != 'draft'", (customer_id,)):
            if exclude_order_id is not None \
                    and order["id"] == exclude_order_id:
                continue
            if self._open_invoice_for_order(order["id"]):
                continue  # counted via the invoice above
            paid = self._paid_cents("order", order["id"])
            if order["status"] == "cancelled":
                total += max(0, order["cancellation_fee_cents"] - paid)
            else:
                total += max(0, order["gross_cents"] - paid)
        for sale in self.store.query(
                "SELECT * FROM sales WHERE customer_id = ? "
                "AND status = 'completed'", (customer_id,)):
            total += max(0, sale["gross_cents"]
                         - self._paid_cents("sale", sale["id"]))
        return total

    def check_credit(self, customer: dict, additional_cents: int, *,
                     exclude_order_id=None) -> None:
        """Raise ConflictError if new credit would break the limit.

        A corporate account with credit_limit_cents = 0 is cash-only:
        taking on any unpaid balance is refused until a limit is set
        (fully prepaid amounts need no credit and always pass).
        Retail customers are not credit-checked here (they pay at
        purchase; invoices for them are receipts of amounts due now).
        """
        if customer["kind"] != "corporate":
            return
        if additional_cents <= 0:
            return
        limit = customer["credit_limit_cents"]
        if limit == 0:
            raise ConflictError(
                f"Corporate customer {customer['name']!r} has no credit "
                "limit set (cash-only); set a limit or take payment "
                "in full first.")
        outstanding = self.customer_outstanding_cents(
            customer["id"], exclude_order_id=exclude_order_id)
        if outstanding + additional_cents > limit:
            raise ConflictError(
                f"Credit limit exceeded for {customer['name']!r}: "
                f"outstanding {outstanding} + new {additional_cents} "
                f"> limit {limit} cents.")

    def add_occasion(self, customer_id, *, kind="birthday",
                     recipient_name="", month, day, year=None,
                     remind_days_before=7, notes="") -> dict:
        month = d.validate_int(month, "month", minimum=1, maximum=12)
        day = d.validate_int(day, "day", minimum=1, maximum=31)
        # Validate against a leap year so Feb 29 occasions are allowed.
        try:
            date(2024, month, day)
        except ValueError:
            raise ValidationError(
                f"Invalid occasion date: month {month}, day {day}.") from None
        if year is not None:
            year = d.validate_int(year, "year", minimum=1900, maximum=9999)
        values = {
            "customer_id": customer_id,
            "kind": d.validate_choice(kind, "kind", d.OCCASION_KINDS),
            "recipient_name": d.validate_text(recipient_name,
                                              "recipient_name",
                                              max_length=200),
            "month": month, "day": day, "year": year,
            "remind_days_before": d.validate_int(
                remind_days_before, "remind_days_before", minimum=0,
                maximum=365),
            "notes": d.validate_text(notes, "notes"),
        }
        with self.store.transaction():
            _row(self.store, "customers", customer_id, "customer")
            occasion_id = self._insert("occasions", values)
        return _row(self.store, "occasions", occasion_id, "occasion")

    def list_occasions(self, *, customer_id=None) -> list[dict]:
        sql = ("SELECT o.*, c.name AS customer_name FROM occasions o "
               "JOIN customers c ON c.id = o.customer_id WHERE 1 = 1")
        params: list = []
        if customer_id is not None:
            sql += " AND o.customer_id = ?"
            params.append(d.validate_id(customer_id, "customer_id"))
        return self.store.query(sql + " ORDER BY o.month, o.day", params)

    def upcoming_occasions(self, *, within_days=14, on=None) -> list[dict]:
        """Occasions whose next occurrence is within the window.

        Includes occasions still inside their reminder lead time even
        when ``within_days`` is smaller than the lead time? No: the
        window is explicit; each row also reports ``remind_on`` and
        ``reminder_due`` so callers can filter either way.
        """
        day = d.parse_date(on) if on is not None else date.today()
        d.validate_int(within_days, "within_days", minimum=0, maximum=366)
        results = []
        for occasion in self.list_occasions():
            nxt = None
            for year in (day.year, day.year + 1):
                try:
                    candidate = date(year, occasion["month"],
                                     occasion["day"])
                except ValueError:  # Feb 29 in a non-leap year -> Feb 28
                    candidate = date(year, occasion["month"], 28)
                if candidate >= day:
                    nxt = candidate
                    break
            if nxt is None:
                continue
            days_until = (nxt - day).days
            if days_until <= within_days:
                row = dict(occasion)
                row["next_on"] = nxt.isoformat()
                row["days_until"] = days_until
                remind_on = d.add_days(nxt, -occasion["remind_days_before"])
                row["remind_on"] = remind_on.isoformat()
                row["reminder_due"] = remind_on <= day
                results.append(row)
        results.sort(key=lambda r: (r["days_until"], r["customer_name"]))
        return results

    # -- delivery zones & slots -----------------------------------------
    def add_delivery_zone(self, name, *, fee_cents=0,
                          min_order_cents=0) -> dict:
        values = {
            "name": d.validate_name(name),
            "fee_cents": d.validate_cents(fee_cents, "fee_cents"),
            "min_order_cents": d.validate_cents(min_order_cents,
                                                "min_order_cents"),
        }
        with self.store.transaction():
            zone_id = self._insert("delivery_zones", values)
        return _row(self.store, "delivery_zones", zone_id, "delivery_zone")

    def get_delivery_zone(self, zone_id) -> dict:
        return _row(self.store, "delivery_zones", zone_id, "delivery_zone")

    def list_delivery_zones(self, *, active_only=False) -> list[dict]:
        sql = "SELECT * FROM delivery_zones"
        if active_only:
            sql += " WHERE active = 1"
        return self.store.query(sql + " ORDER BY name")

    def deactivate_delivery_zone(self, zone_id) -> dict:
        with self.store.transaction():
            _row(self.store, "delivery_zones", zone_id, "delivery_zone")
            self._update("delivery_zones", zone_id, {"active": 0})
        return _row(self.store, "delivery_zones", zone_id, "delivery_zone")

    def add_delivery_slot(self, slot_date, start_time, end_time, *,
                          capacity=10) -> dict:
        day = d.parse_date(slot_date)
        start = d.parse_time_of_day(start_time, "start_time")
        end = d.parse_time_of_day(end_time, "end_time")
        if end <= start:
            raise ValidationError("Slot end_time must be after start_time.")
        values = {
            "slot_date": day.isoformat(), "start_time": start,
            "end_time": end,
            "capacity": d.validate_int(capacity, "capacity", minimum=1,
                                       maximum=d.MAX_QUANTITY),
        }
        with self.store.transaction():
            slot_id = self._insert("delivery_slots", values)
        return self.get_delivery_slot(slot_id)

    def get_delivery_slot(self, slot_id) -> dict:
        row = _row(self.store, "delivery_slots", slot_id, "delivery_slot")
        row["booked"] = self._slot_booked(slot_id)
        row["remaining"] = row["capacity"] - row["booked"]
        return row

    def _slot_booked(self, slot_id, *, exclude_order_id=None) -> int:
        sql = ("SELECT COUNT(*) AS n FROM orders WHERE delivery_slot_id = ? "
               "AND status NOT IN ('cancelled', 'draft')")
        params: list = [slot_id]
        if exclude_order_id is not None:
            sql += " AND id != ?"
            params.append(exclude_order_id)
        return self.store.query_one(sql, params)["n"]

    def list_delivery_slots(self, *, slot_date=None) -> list[dict]:
        sql = "SELECT id FROM delivery_slots WHERE 1 = 1"
        params: list = []
        if slot_date is not None:
            sql += " AND slot_date = ?"
            params.append(d.parse_date(slot_date).isoformat())
        return [self.get_delivery_slot(row["id"]) for row in self.store.query(
            sql + " ORDER BY slot_date, start_time", params)]

    # -- staff & shifts ---------------------------------------------------
    def add_staff(self, name, *, role="florist", phone="",
                  hourly_rate_cents=0, max_orders_per_day=20,
                  max_deliveries_per_slot=8) -> dict:
        values = {
            "name": d.validate_name(name),
            "role": d.validate_choice(role, "role", d.STAFF_ROLES),
            "phone": d.validate_phone(phone),
            "hourly_rate_cents": d.validate_cents(hourly_rate_cents,
                                                  "hourly_rate_cents"),
            "max_orders_per_day": d.validate_int(
                max_orders_per_day, "max_orders_per_day", minimum=1,
                maximum=d.MAX_QUANTITY),
            "max_deliveries_per_slot": d.validate_int(
                max_deliveries_per_slot, "max_deliveries_per_slot",
                minimum=1, maximum=d.MAX_QUANTITY),
        }
        with self.store.transaction():
            staff_id = self._insert("staff", values)
        return _row(self.store, "staff", staff_id, "staff")

    def get_staff(self, staff_id) -> dict:
        return _row(self.store, "staff", staff_id, "staff")

    def list_staff(self, *, role=None, active_only=False) -> list[dict]:
        sql = "SELECT * FROM staff WHERE 1 = 1"
        params: list = []
        if role is not None:
            sql += " AND role = ?"
            params.append(d.validate_choice(role, "role", d.STAFF_ROLES))
        if active_only:
            sql += " AND active = 1"
        return self.store.query(sql + " ORDER BY name", params)

    def deactivate_staff(self, staff_id) -> dict:
        with self.store.transaction():
            self.get_staff(staff_id)
            self._update("staff", staff_id, {"active": 0})
        return self.get_staff(staff_id)

    def add_shift(self, staff_id, start_at, end_at, *, notes="") -> dict:
        start = d.parse_datetime(start_at)
        end = d.parse_datetime(end_at)
        if end <= start:
            raise ValidationError("Shift must end after it starts.")
        if end - start > timedelta(days=2):
            raise ValidationError("Shift is longer than 48 hours.")
        with self.store.transaction():
            member = self.get_staff(staff_id)
            if not member["active"]:
                raise ConflictError(f"Staff member {staff_id} is inactive.")
            for shift in self.store.query(
                    "SELECT * FROM shifts WHERE staff_id = ? "
                    "AND status != 'cancelled'", (staff_id,)):
                if d.overlaps(d.format_datetime(start), d.format_datetime(end),
                              shift["start_at"], shift["end_at"]):
                    raise ConflictError(
                        f"Shift overlaps existing shift {shift['id']} for "
                        f"{member['name']}.")
            shift_id = self._insert("shifts", {
                "staff_id": staff_id,
                "start_at": d.format_datetime(start),
                "end_at": d.format_datetime(end),
                "notes": d.validate_text(notes, "notes"),
            })
        return self.get_shift(shift_id)

    def get_shift(self, shift_id) -> dict:
        row = _row(self.store, "shifts", shift_id, "shift")
        member = self.get_staff(row["staff_id"])
        row["staff_name"] = member["name"]
        row["labor_cost_cents"] = d.labor_cost_cents(
            d.parse_datetime(row["start_at"]),
            d.parse_datetime(row["end_at"]), member["hourly_rate_cents"])
        return row

    def list_shifts(self, *, staff_id=None, since=None, until=None) -> list[dict]:
        sql = "SELECT id FROM shifts WHERE 1 = 1"
        params: list = []
        if staff_id is not None:
            sql += " AND staff_id = ?"
            params.append(d.validate_id(staff_id, "staff_id"))
        if since is not None:
            sql += " AND end_at > ?"
            params.append(d.format_datetime(d.parse_datetime(since)))
        if until is not None:
            sql += " AND start_at < ?"
            params.append(d.format_datetime(d.parse_datetime(until)))
        return [self.get_shift(row["id"]) for row in self.store.query(
            sql + " ORDER BY start_at", params)]

    def set_shift_status(self, shift_id, status) -> dict:
        status = d.validate_choice(status, "status", d.SHIFT_STATUSES)
        with self.store.transaction():
            shift = _row(self.store, "shifts", shift_id, "shift")
            if shift["status"] == "cancelled" and status != "cancelled":
                raise ConflictError("A cancelled shift cannot be revived.")
            self._update("shifts", shift_id, {"status": status})
        return self.get_shift(shift_id)

    # -- order line normalization ---------------------------------------
    def _normalize_lines(self, lines, customer=None, *,
                         allow_inactive_arrangements=False) -> list[dict]:
        """Validate priced lines; fill price/discount defaults.

        Each line: {arrangement_id? , description?, qty,
        unit_price_cents?, discount_percent?}. A line needs an
        arrangement or a description. Defaults: the arrangement's
        effective price (base + configured addon prices), and the
        customer's discount when no discount is given. Inactive
        arrangements cannot be ordered/sold/quoted (invoicing an
        existing order passes allow_inactive_arrangements=True,
        since the goods were already ordered while active).
        """
        if not lines:
            raise ValidationError("At least one line is required.")
        normalized = []
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError("Each line must be an object.")
            arrangement_id = line.get("arrangement_id")
            description = d.validate_text(line.get("description", ""),
                                          "description", max_length=500)
            qty = d.validate_int(line.get("qty"), "qty", minimum=1,
                                 maximum=d.MAX_QUANTITY)
            if arrangement_id is not None:
                arrangement = _row(self.store, "arrangements",
                                   arrangement_id, "arrangement")
                if not arrangement["active"] \
                        and not allow_inactive_arrangements:
                    raise ConflictError(
                        f"Arrangement {arrangement_id} "
                        f"({arrangement['name']}) is inactive and "
                        "cannot be ordered.")
                if not description:
                    description = arrangement["name"]
                addon_price = self.store.query_one(
                    "SELECT COALESCE(SUM(a.qty * ad.price_cents), 0) "
                    "AS total FROM arrangement_addons a "
                    "JOIN addons ad ON ad.id = a.addon_id "
                    "WHERE a.arrangement_id = ?",
                    (arrangement_id,))["total"]
                default_price = arrangement["price_cents"] + addon_price
            else:
                if not description:
                    raise ValidationError(
                        "A line needs an arrangement_id or a description.")
                default_price = None
            price = line.get("unit_price_cents")
            if price is None:
                if default_price is None:
                    raise ValidationError(
                        "unit_price_cents is required for a custom line.")
                price = default_price
            price = d.validate_cents(price, "unit_price_cents")
            discount = line.get("discount_percent")
            if discount is None:
                discount = customer["discount_percent"] if customer else 0
            discount = d.validate_int(discount, "discount_percent",
                                      minimum=0, maximum=100)
            normalized.append({
                "arrangement_id": arrangement_id,
                "description": description, "qty": qty,
                "unit_price_cents": price, "discount_percent": discount,
                "line_gross_cents": d.line_gross_cents(qty, price, discount),
            })
        return normalized

    # -- orders -----------------------------------------------------------
    def create_order(self, customer_id, lines, *, scheduled_at,
                     kind="standard", fulfillment="pickup",
                     delivery_zone_id=None, delivery_slot_id=None,
                     recipient_name="", recipient_phone="",
                     recipient_address="", card_message="",
                     substitution_note="", florist_id=None, driver_id=None,
                     deposit_percent=None, notes="",
                     quote_id=None, subscription_id=None,
                     subscription_due_on=None) -> dict:
        kind = d.validate_choice(kind, "kind", d.ORDER_KINDS)
        fulfillment = d.validate_choice(fulfillment, "fulfillment",
                                        d.FULFILLMENT_KINDS)
        scheduled = d.parse_datetime(scheduled_at)
        if deposit_percent is None:
            deposit_percent = (d.DEFAULT_EVENT_DEPOSIT_PERCENT
                               if kind in ("event", "wedding") else 0)
        deposit_percent = d.validate_int(deposit_percent, "deposit_percent",
                                         minimum=0, maximum=100)
        with self.store.transaction():
            customer = _row(self.store, "customers", customer_id, "customer")
            if not customer["active"]:
                raise ConflictError(
                    f"Customer {customer_id} ({customer['name']}) is "
                    "inactive; new orders are blocked.")
            normalized = self._normalize_lines(lines, customer)
            fee = 0
            if fulfillment == "delivery":
                if delivery_zone_id is None:
                    raise ValidationError(
                        "delivery_zone_id is required for delivery orders.")
                zone = self.get_delivery_zone(delivery_zone_id)
                if not zone["active"]:
                    raise ConflictError(
                        f"Delivery zone {delivery_zone_id} "
                        f"({zone['name']}) is inactive.")
                fee = zone["fee_cents"]
                lines_total = sum(l["line_gross_cents"] for l in normalized)
                if lines_total < zone["min_order_cents"]:
                    raise ConflictError(
                        f"Order lines total {lines_total} cents is below "
                        f"the {zone['name']} minimum of "
                        f"{zone['min_order_cents']} cents.")
                if not d.validate_text(recipient_address,
                                       "recipient_address"):
                    raise ValidationError(
                        "recipient_address is required for delivery.")
                if delivery_slot_id is not None:
                    slot = _row(self.store, "delivery_slots",
                                delivery_slot_id, "delivery_slot")
                    if slot["slot_date"] != scheduled.date().isoformat():
                        raise ValidationError(
                            "Delivery slot date does not match the "
                            "scheduled date.")
                    scheduled_time = scheduled.strftime("%H:%M")
                    if not slot["start_time"] <= scheduled_time \
                            < slot["end_time"]:
                        raise ValidationError(
                            f"Scheduled time {scheduled_time} is outside "
                            f"the delivery slot window "
                            f"{slot['start_time']}-{slot['end_time']}.")
            else:
                if delivery_zone_id is not None or delivery_slot_id is not None:
                    raise ValidationError(
                        "Pickup orders take no delivery zone or slot.")
                if driver_id is not None:
                    raise ValidationError(
                        "Pickup orders take no driver.")
            totals = d.totals_from_lines(
                [(l["qty"], l["unit_price_cents"], l["discount_percent"])
                 for l in normalized],
                extras_cents=fee, deposit_percent=deposit_percent)
            order_id = self._insert("orders", {
                "customer_id": customer_id, "kind": kind,
                "status": "draft", "fulfillment": fulfillment,
                "scheduled_at": d.format_datetime(scheduled),
                "delivery_zone_id": delivery_zone_id,
                "delivery_slot_id": delivery_slot_id,
                "delivery_fee_cents": fee,
                "recipient_name": d.validate_text(recipient_name,
                                                  "recipient_name",
                                                  max_length=200),
                "recipient_phone": d.validate_phone(recipient_phone),
                "recipient_address": d.validate_text(
                    recipient_address, "recipient_address", max_length=500),
                "card_message": d.validate_text(card_message, "card_message",
                                                max_length=1000),
                "substitution_note": d.validate_text(
                    substitution_note, "substitution_note", max_length=1000),
                "florist_id": None, "driver_id": None,
                "quote_id": quote_id, "subscription_id": subscription_id,
                "subscription_due_on": subscription_due_on,
                "subtotal_cents": totals["subtotal_cents"],
                "discount_cents": totals["discount_cents"],
                "net_cents": totals["net_cents"],
                "vat_cents": totals["vat_cents"],
                "gross_cents": totals["gross_cents"],
                "deposit_percent": deposit_percent,
                "deposit_required_cents": totals["deposit_required_cents"],
                "notes": d.validate_text(notes, "notes"),
            })
            for line in normalized:
                self._insert("order_lines", {"order_id": order_id, **line})
            if florist_id is not None:
                self.assign_florist(order_id, florist_id)
            if driver_id is not None:
                self.assign_driver(order_id, driver_id)
        return self.get_order(order_id)

    def get_order(self, order_id) -> dict:
        row = _row(self.store, "orders", order_id, "order")
        row["lines"] = self.store.query(
            "SELECT * FROM order_lines WHERE order_id = ? ORDER BY id",
            (order_id,))
        row["customer_name"] = self.store.query_one(
            "SELECT name FROM customers WHERE id = ?",
            (row["customer_id"],))["name"]
        paid = self._paid_cents("order", order_id)
        row["paid_cents"] = paid
        if row["status"] == "cancelled":
            row["balance_cents"] = row["cancellation_fee_cents"] - paid
            row["refund_due_cents"] = max(
                0, paid - row["cancellation_fee_cents"])
        else:
            row["balance_cents"] = row["gross_cents"] - paid
            row["refund_due_cents"] = 0
        return row

    def list_orders(self, *, status=None, customer_id=None, since=None,
                    until=None, fulfillment=None) -> list[dict]:
        sql = "SELECT id FROM orders WHERE 1 = 1"
        params: list = []
        if status is not None:
            sql += " AND status = ?"
            params.append(d.validate_choice(status, "status",
                                            d.ORDER_STATUSES))
        if customer_id is not None:
            sql += " AND customer_id = ?"
            params.append(d.validate_id(customer_id, "customer_id"))
        if fulfillment is not None:
            sql += " AND fulfillment = ?"
            params.append(d.validate_choice(fulfillment, "fulfillment",
                                            d.FULFILLMENT_KINDS))
        if since is not None:
            sql += " AND scheduled_at >= ?"
            params.append(d.format_datetime(d.parse_datetime(since)))
        if until is not None:
            sql += " AND scheduled_at < ?"
            params.append(d.format_datetime(d.parse_datetime(until)))
        return [self.get_order(row["id"]) for row in self.store.query(
            sql + " ORDER BY scheduled_at, id", params)]

    def _check_slot_capacity(self, order: dict) -> None:
        if order["delivery_slot_id"] is None:
            return
        slot = _row(self.store, "delivery_slots",
                    order["delivery_slot_id"], "delivery_slot")
        booked = self._slot_booked(slot["id"], exclude_order_id=order["id"])
        if booked >= slot["capacity"]:
            raise ConflictError(
                f"Delivery slot {slot['slot_date']} {slot['start_time']}-"
                f"{slot['end_time']} is full ({booked}/{slot['capacity']}).")

    def assign_florist(self, order_id, florist_id) -> dict:
        """Assign a florist, enforcing the per-day order capacity."""
        with self.store.transaction():
            order = _row(self.store, "orders", order_id, "order")
            if order["status"] in ("delivered", "picked_up", "cancelled"):
                raise ConflictError(
                    f"Order {order_id} is {order['status']}; assignment "
                    "is closed.")
            member = self.get_staff(florist_id)
            if member["role"] not in ("florist", "manager"):
                raise ValidationError(
                    f"{member['name']} is a {member['role']}, not a florist.")
            if not member["active"]:
                raise ConflictError(f"Staff member {florist_id} is inactive.")
            day = order["scheduled_at"][:10]
            assigned = self.store.query_one(
                "SELECT COUNT(*) AS n FROM orders WHERE florist_id = ? "
                "AND substr(scheduled_at, 1, 10) = ? AND id != ? "
                "AND status NOT IN ('cancelled')",
                (florist_id, day, order_id))["n"]
            if assigned >= member["max_orders_per_day"]:
                raise ConflictError(
                    f"{member['name']} already has {assigned} orders on "
                    f"{day} (capacity {member['max_orders_per_day']}).")
            self._update("orders", order_id, {"florist_id": florist_id})
        return self.get_order(order_id)

    def _delivery_window(self, order: dict):
        """(start, end) datetimes a delivery occupies for its driver.

        Slotted orders occupy their slot window; unslotted orders
        occupy one hour from the scheduled time. Capacity is checked
        by actual time overlap, so overlapping slots and slot/no-slot
        mixes are treated symmetrically.
        """
        if order["delivery_slot_id"] is not None:
            slot = _row(self.store, "delivery_slots",
                        order["delivery_slot_id"], "delivery_slot")
            day = d.parse_date(slot["slot_date"])
            start = datetime.combine(
                day, time.fromisoformat(slot["start_time"]))
            end = datetime.combine(
                day, time.fromisoformat(slot["end_time"]))
            return start, end
        start = d.parse_datetime(order["scheduled_at"])
        return start, start + timedelta(hours=1)

    def assign_driver(self, order_id, driver_id) -> dict:
        """Assign a driver, enforcing per-window delivery capacity.

        The driver's other (non-cancelled) deliveries whose windows
        actually overlap this order's window count against
        max_deliveries_per_slot, whatever slots they use.
        """
        with self.store.transaction():
            order = _row(self.store, "orders", order_id, "order")
            if order["fulfillment"] != "delivery":
                raise ValidationError("Only delivery orders take a driver.")
            if order["status"] in ("delivered", "picked_up", "cancelled"):
                raise ConflictError(
                    f"Order {order_id} is {order['status']}; assignment "
                    "is closed.")
            member = self.get_staff(driver_id)
            if member["role"] not in ("driver", "manager"):
                raise ValidationError(
                    f"{member['name']} is a {member['role']}, not a driver.")
            if not member["active"]:
                raise ConflictError(f"Staff member {driver_id} is inactive.")
            start, end = self._delivery_window(order)
            assigned = 0
            for other in self.store.query(
                    "SELECT * FROM orders WHERE driver_id = ? "
                    "AND id != ? AND status != 'cancelled' "
                    "AND fulfillment = 'delivery'",
                    (driver_id, order_id)):
                other_start, other_end = self._delivery_window(other)
                if d.overlaps(start, end, other_start, other_end):
                    assigned += 1
            if assigned >= member["max_deliveries_per_slot"]:
                raise ConflictError(
                    f"{member['name']} already has {assigned} deliveries "
                    f"overlapping this delivery window (capacity "
                    f"{member['max_deliveries_per_slot']}).")
            self._update("orders", order_id, {"driver_id": driver_id})
        return self.get_order(order_id)

    def set_substitution_note(self, order_id, note) -> dict:
        """Record how substitutions may be handled for this order."""
        with self.store.transaction():
            order = _row(self.store, "orders", order_id, "order")
            if order["status"] in ("delivered", "picked_up", "cancelled",
                                   "out_for_delivery"):
                raise ConflictError(
                    f"Order {order_id} is {order['status']}; the "
                    "substitution note is closed.")
            self._update("orders", order_id, {
                "substitution_note": d.validate_text(
                    note, "substitution_note", max_length=1000)})
        return self.get_order(order_id)

    def _order_stem_requirements(self, order_id) -> dict[int, int]:
        requirements: dict[int, int] = {}
        for line in self.store.query(
                "SELECT * FROM order_lines WHERE order_id = ?", (order_id,)):
            if line["arrangement_id"] is None:
                continue
            for recipe in self.store.query(
                    "SELECT variety_id, stems FROM recipe_lines "
                    "WHERE arrangement_id = ?", (line["arrangement_id"],)):
                requirements[recipe["variety_id"]] = (
                    requirements.get(recipe["variety_id"], 0)
                    + recipe["stems"] * line["qty"])
        return requirements

    def order_stock_check(self, order_id, *, on=None) -> dict:
        """Per-variety requirement vs usable stock for production."""
        order = _row(self.store, "orders", order_id, "order")
        day = (d.parse_date(on) if on is not None
               else d.parse_date(order["scheduled_at"][:10]))
        rows = []
        ok = True
        for variety_id, needed in sorted(
                self._order_stem_requirements(order_id).items()):
            variety = _row(self.store, "varieties", variety_id, "variety")
            usable = self.usable_stems(variety_id, on=day)
            rows.append({
                "variety_id": variety_id, "variety_name": variety["name"],
                "color": variety["color"], "needed_stems": needed,
                "usable_stems": usable,
                "shortfall_stems": max(0, needed - usable)})
            ok = ok and usable >= needed
        return {"order_id": order_id, "on": day.isoformat(), "ok": ok,
                "already_consumed": bool(order["stock_consumed"]),
                "lines": rows}

    def transition_order(self, order_id, new_status, *, deposit_cents=None,
                         deposit_method="cash", at=None,
                         production_on=None) -> dict:
        """Move an order through its lifecycle, enforcing all gates.

        - draft -> confirmed: slot capacity; event/wedding deposit
          gate (paid deposits must cover deposit_required; pass
          ``deposit_cents`` to record the deposit in the same step).
        - confirmed -> in_production: consumes recipe stems FEFO
          atomically; insufficient stock aborts with no writes.
        - ready -> out_for_delivery requires a driver (delivery);
          ready -> picked_up is pickup-only, and vice versa.
        - -> cancelled: fee by hours before the scheduled time.
        """
        new_status = d.validate_choice(new_status, "status",
                                       d.ORDER_STATUSES)
        moment = d.parse_datetime(at) if at is not None else datetime.now()
        with self.store.transaction():
            order = _row(self.store, "orders", order_id, "order")
            allowed = d.ORDER_TRANSITIONS[order["status"]]
            if new_status not in allowed:
                raise ConflictError(
                    f"Order {order_id} cannot move from "
                    f"{order['status']} to {new_status}.")
            if new_status == "out_for_delivery":
                if order["fulfillment"] != "delivery":
                    raise ConflictError(
                        "Pickup orders are collected, not sent out "
                        "for delivery.")
                if order["driver_id"] is None:
                    raise ConflictError(
                        "Assign a driver before sending the order out "
                        "for delivery.")
            if new_status == "picked_up" and order["fulfillment"] != "pickup":
                raise ConflictError(
                    "Delivery orders are delivered, not picked up.")
            if new_status == "confirmed":
                self._check_slot_capacity(order)
                if deposit_cents is not None:
                    self.record_payment(
                        "order", order_id, deposit_cents, kind="deposit",
                        method=deposit_method,
                        paid_on=moment.date())
                required = order["deposit_required_cents"]
                paid = self._deposit_paid_cents("order", order_id)
                if paid < required:
                    raise ConflictError(
                        f"Deposit gate: order {order_id} needs a deposit "
                        f"of {required} cents before confirmation; "
                        f"{paid} paid so far (only deposit/regular "
                        "payments count).")
                # Corporate credit: confirming commits the unpaid
                # balance against the customer's limit.
                customer = _row(self.store, "customers",
                                order["customer_id"], "customer")
                balance = order["gross_cents"] - self._paid_cents(
                    "order", order_id)
                self.check_credit(customer, max(0, balance),
                                  exclude_order_id=order_id)
            if new_status == "in_production" and not order["stock_consumed"]:
                day = (d.parse_date(production_on)
                       if production_on is not None else moment.date())
                for variety_id, needed in sorted(
                        self._order_stem_requirements(order_id).items()):
                    self._consume_fefo(
                        variety_id, needed, on=day, kind="production",
                        reason=f"order {order_id} production",
                        ref_type="order", ref_id=order_id)
                self._update("orders", order_id, {"stock_consumed": 1})
            values = {"status": new_status,
                      "updated_at": d.format_datetime(moment)}
            if new_status == "cancelled":
                scheduled = d.parse_datetime(order["scheduled_at"])
                hours_before = d.whole_hours_between(moment, scheduled)
                # A draft was never committed: no cancellation fee.
                if order["status"] == "draft":
                    percent, fee = 0, 0
                else:
                    percent, fee = d.cancellation_fee(
                        order["gross_cents"], hours_before)
                values.update({
                    "cancellation_fee_percent": percent,
                    "cancellation_fee_cents": fee,
                    "cancelled_at": d.format_datetime(moment),
                })
            self._update("orders", order_id, values)
        return self.get_order(order_id)

    def cancel_order(self, order_id, *, at=None) -> dict:
        return self.transition_order(order_id, "cancelled", at=at)

    # -- payments ---------------------------------------------------------
    _PAYABLE = {"order": "orders", "invoice": "invoices",
                "quote": "quotes", "sale": "sales"}

    def record_payment(self, entity_type, entity_id, amount_cents, *,
                       kind="payment", method="cash", paid_on=None,
                       notes="") -> dict:
        if entity_type not in self._PAYABLE:
            raise ValidationError(
                f"entity_type must be one of {', '.join(self._PAYABLE)}.")
        kind = d.validate_choice(kind, "kind", d.PAYMENT_KINDS)
        method = d.validate_choice(method, "method", d.PAYMENT_METHODS)
        amount = d.validate_cents(amount_cents, "amount_cents",
                                  allow_zero=False)
        if kind == "cancellation_fee" and entity_type != "order":
            raise ValidationError(
                "cancellation_fee payments belong on an order, "
                f"not a {entity_type}.")
        day = d.parse_date(paid_on) if paid_on is not None else date.today()
        with self.store.transaction():
            entity = _row(self.store, self._PAYABLE[entity_type], entity_id,
                          entity_type)
            if entity_type == "invoice" and entity["status"] == "void":
                raise ConflictError("Cannot pay a void invoice.")
            if entity_type == "sale" and entity["status"] == "void":
                raise ConflictError("Cannot pay a void sale.")
            if entity_type == "quote" and entity["status"] in (
                    "converted", "cancelled", "expired") \
                    and kind != "refund":
                # Money paid on a dead quote would vanish: converted
                # quotes are settled through their order, cancelled /
                # expired quotes take no new money. Refunds of money
                # already held remain possible.
                target = (f"order {entity['converted_order_id']}"
                          if entity["status"] == "converted"
                          and entity["converted_order_id"] else None)
                raise ConflictError(
                    f"Quote {entity_id} is {entity['status']}; payments "
                    "are no longer accepted on it"
                    + (f" - pay {target} instead." if target else "."))
            if entity_type == "quote" and kind != "refund" \
                    and entity["valid_until"] \
                    and entity["valid_until"] < day.isoformat():
                raise ConflictError(
                    f"Quote {entity_id} expired on "
                    f"{entity['valid_until']}; payments are no longer "
                    "accepted on it.")
            if entity_type == "order":
                invoice = self._open_invoice_for_order(entity_id)
                if invoice is not None:
                    raise ConflictError(
                        f"Order {entity_id} is invoiced on invoice "
                        f"{invoice['id']}; record payments and refunds "
                        "on the invoice so the balance stays in one "
                        "place.")
                if entity["status"] == "cancelled" and kind != "refund":
                    # Paying the cancellation fee itself is allowed.
                    if kind != "cancellation_fee":
                        raise ConflictError(
                            "Order is cancelled; only its cancellation "
                            "fee or a refund can be recorded.")
            if entity_type == "invoice":
                paid = self._invoice_paid_cents(entity)
            else:
                paid = self._paid_cents(entity_type, entity_id)
            if kind == "refund":
                if amount > paid:
                    raise ConflictError(
                        f"Refund of {amount} exceeds {paid} paid so far.")
            else:
                if entity_type == "order" \
                        and entity["status"] == "cancelled":
                    ceiling = entity["cancellation_fee_cents"]
                else:
                    ceiling = entity["gross_cents"]
                if paid + amount > ceiling:
                    raise ConflictError(
                        f"Overpayment: {paid} already paid of {ceiling} "
                        f"cents; cannot add {amount}.")
            payment_id = self._insert("payments", {
                "entity_type": entity_type, "entity_id": entity_id,
                "kind": kind, "amount_cents": amount, "method": method,
                "paid_on": day.isoformat(),
                "notes": d.validate_text(notes, "notes"),
            })
            if entity_type == "invoice":
                new_paid = self._invoice_paid_cents(entity)
                if new_paid >= entity["gross_cents"] \
                        and entity["status"] == "open":
                    self._update("invoices", entity_id, {"status": "paid"})
                elif new_paid < entity["gross_cents"] \
                        and entity["status"] == "paid":
                    self._update("invoices", entity_id, {"status": "open"})
        return _row(self.store, "payments", payment_id, "payment")

    def list_payments(self, *, entity_type=None, entity_id=None) -> list[dict]:
        sql = "SELECT * FROM payments WHERE 1 = 1"
        params: list = []
        if entity_type is not None:
            if entity_type not in self._PAYABLE:
                raise ValidationError("Unknown entity_type.")
            sql += " AND entity_type = ?"
            params.append(entity_type)
        if entity_id is not None:
            sql += " AND entity_id = ?"
            params.append(d.validate_id(entity_id, "entity_id"))
        return self.store.query(sql + " ORDER BY paid_on, id", params)

    # -- quotes -------------------------------------------------------------
    def create_quote(self, customer_id, lines, *, event_at, title="",
                     guaranteed_minimum_cents=0, deposit_percent=None,
                     valid_until=None, notes="") -> dict:
        if deposit_percent is None:
            deposit_percent = d.DEFAULT_QUOTE_DEPOSIT_PERCENT
        deposit_percent = d.validate_int(deposit_percent, "deposit_percent",
                                         minimum=0, maximum=100)
        minimum = d.validate_cents(guaranteed_minimum_cents,
                                   "guaranteed_minimum_cents")
        event = d.parse_datetime(event_at)
        valid = (d.parse_date(valid_until).isoformat()
                 if valid_until is not None else None)
        with self.store.transaction():
            customer = _row(self.store, "customers", customer_id, "customer")
            if not customer["active"]:
                raise ConflictError(
                    f"Customer {customer_id} ({customer['name']}) is "
                    "inactive; new quotes are blocked.")
            normalized = self._normalize_lines(lines, customer)
            totals = d.totals_from_lines(
                [(l["qty"], l["unit_price_cents"], l["discount_percent"])
                 for l in normalized], deposit_percent=deposit_percent)
            quote_id = self._insert("quotes", {
                "customer_id": customer_id,
                "title": d.validate_text(title, "title", max_length=200),
                "event_at": d.format_datetime(event), "status": "draft",
                "guaranteed_minimum_cents": minimum,
                "deposit_percent": deposit_percent,
                "subtotal_cents": totals["subtotal_cents"],
                "discount_cents": totals["discount_cents"],
                "net_cents": totals["net_cents"],
                "vat_cents": totals["vat_cents"],
                "gross_cents": totals["gross_cents"],
                "deposit_required_cents": totals["deposit_required_cents"],
                "valid_until": valid,
                "notes": d.validate_text(notes, "notes"),
            })
            for line in normalized:
                self._insert("quote_lines", {"quote_id": quote_id, **line})
        return self.get_quote(quote_id)

    def get_quote(self, quote_id) -> dict:
        row = _row(self.store, "quotes", quote_id, "quote")
        row["lines"] = self.store.query(
            "SELECT * FROM quote_lines WHERE quote_id = ? ORDER BY id",
            (quote_id,))
        row["customer_name"] = self.store.query_one(
            "SELECT name FROM customers WHERE id = ?",
            (row["customer_id"],))["name"]
        row["paid_cents"] = self._paid_cents("quote", quote_id)
        row["meets_guaranteed_minimum"] = (
            row["gross_cents"] >= row["guaranteed_minimum_cents"])
        row["shortfall_cents"] = max(
            0, row["guaranteed_minimum_cents"] - row["gross_cents"])
        return row

    def list_quotes(self, *, status=None, customer_id=None) -> list[dict]:
        sql = "SELECT id FROM quotes WHERE 1 = 1"
        params: list = []
        if status is not None:
            sql += " AND status = ?"
            params.append(d.validate_choice(status, "status",
                                            d.QUOTE_STATUSES))
        if customer_id is not None:
            sql += " AND customer_id = ?"
            params.append(d.validate_id(customer_id, "customer_id"))
        return [self.get_quote(row["id"]) for row in self.store.query(
            sql + " ORDER BY event_at, id", params)]

    def transition_quote(self, quote_id, new_status) -> dict:
        new_status = d.validate_choice(new_status, "status",
                                       d.QUOTE_STATUSES)
        if new_status == "converted":
            raise ValidationError(
                "Use convert_quote_to_order to convert a quote.")
        with self.store.transaction():
            quote = _row(self.store, "quotes", quote_id, "quote")
            if new_status not in d.QUOTE_TRANSITIONS[quote["status"]]:
                raise ConflictError(
                    f"Quote {quote_id} cannot move from {quote['status']} "
                    f"to {new_status}.")
            if new_status in ("sent", "accepted") \
                    and quote["valid_until"] \
                    and quote["valid_until"] < date.today().isoformat():
                raise ConflictError(
                    f"Quote {quote_id} expired on "
                    f"{quote['valid_until']} and cannot be "
                    f"{new_status}; issue a new quote.")
            self._update("quotes", quote_id, {"status": new_status})
        return self.get_quote(quote_id)

    def convert_quote_to_order(self, quote_id, *, kind="wedding",
                               fulfillment="delivery",
                               delivery_zone_id=None, delivery_slot_id=None,
                               recipient_name="", recipient_phone="",
                               recipient_address="", card_message="",
                               substitution_note="", scheduled_at=None,
                               notes="") -> dict:
        """Convert a sent or accepted quote into an order.

        Draft quotes cannot convert (send/accept first, so the
        customer has actually agreed), and a quote past its
        valid_until date is expired and cannot convert. The
        guaranteed minimum is enforced. Deposits already paid on
        the quote are carried over to the order as deposit payments.
        """
        kind = d.validate_choice(kind, "kind", ("event", "wedding",
                                                "standard"))
        with self.store.transaction():
            quote = self.get_quote(quote_id)
            if quote["status"] == "draft":
                raise ConflictError(
                    f"Quote {quote_id} is still a draft; mark it sent "
                    "and accepted before converting it to an order.")
            if quote["status"] not in ("sent", "accepted"):
                raise ConflictError(
                    f"Quote {quote_id} is {quote['status']} and cannot "
                    "be converted.")
            if quote["valid_until"] \
                    and quote["valid_until"] < date.today().isoformat():
                raise ConflictError(
                    f"Quote {quote_id} expired on "
                    f"{quote['valid_until']} and cannot be converted; "
                    "issue a new quote.")
            if not quote["meets_guaranteed_minimum"]:
                raise ConflictError(
                    f"Quote total {quote['gross_cents']} cents is below "
                    f"the guaranteed minimum of "
                    f"{quote['guaranteed_minimum_cents']} cents "
                    f"(shortfall {quote['shortfall_cents']}).")
            lines = [{
                "arrangement_id": line["arrangement_id"],
                "description": line["description"], "qty": line["qty"],
                "unit_price_cents": line["unit_price_cents"],
                "discount_percent": line["discount_percent"],
            } for line in quote["lines"]]
            order = self.create_order(
                quote["customer_id"], lines,
                scheduled_at=scheduled_at or quote["event_at"],
                kind=kind, fulfillment=fulfillment,
                delivery_zone_id=delivery_zone_id,
                delivery_slot_id=delivery_slot_id,
                recipient_name=recipient_name,
                recipient_phone=recipient_phone,
                recipient_address=recipient_address,
                card_message=card_message,
                substitution_note=substitution_note,
                deposit_percent=quote["deposit_percent"],
                notes=notes or quote["notes"], quote_id=quote_id)
            carried = 0
            for payment in self.list_payments(entity_type="quote",
                                              entity_id=quote_id):
                if payment["kind"] == "cancellation_fee":
                    continue  # never a deposit; does not carry over
                amount = (-payment["amount_cents"]
                          if payment["kind"] == "refund"
                          else payment["amount_cents"])
                if amount > 0:
                    self._insert("payments", {
                        "entity_type": "order", "entity_id": order["id"],
                        "kind": "deposit", "amount_cents": amount,
                        "method": payment["method"],
                        "paid_on": payment["paid_on"],
                        "notes": f"carried from quote {quote_id}",
                    })
                    carried += amount
                elif amount < 0 and carried >= -amount:
                    self._insert("payments", {
                        "entity_type": "order", "entity_id": order["id"],
                        "kind": "refund", "amount_cents": -amount,
                        "method": payment["method"],
                        "paid_on": payment["paid_on"],
                        "notes": f"carried from quote {quote_id}",
                    })
                    carried += amount
            self._update("quotes", quote_id, {
                "status": "converted", "converted_order_id": order["id"]})
        return self.get_order(order["id"])

    # -- subscriptions ------------------------------------------------------
    def add_subscription(self, customer_id, arrangement_id, *, qty=1,
                         frequency="weekly", start_on=None,
                         fulfillment="delivery", delivery_zone_id=None,
                         recipient_name="", recipient_address="",
                         card_message="", end_on=None, notes="") -> dict:
        frequency = d.validate_choice(frequency, "frequency",
                                      d.SUBSCRIPTION_FREQUENCIES)
        fulfillment = d.validate_choice(fulfillment, "fulfillment",
                                        d.FULFILLMENT_KINDS)
        start = d.parse_date(start_on) if start_on is not None else date.today()
        end = d.parse_date(end_on) if end_on is not None else None
        if end is not None and end < start:
            raise ValidationError("end_on must not be before start_on.")
        if fulfillment == "delivery":
            if delivery_zone_id is None:
                raise ValidationError(
                    "delivery_zone_id is required for delivery "
                    "subscriptions.")
            if not d.validate_text(recipient_address, "recipient_address"):
                raise ValidationError(
                    "recipient_address is required for delivery "
                    "subscriptions.")
        values = {
            "customer_id": customer_id, "arrangement_id": arrangement_id,
            "qty": d.validate_int(qty, "qty", minimum=1,
                                  maximum=d.MAX_QUANTITY),
            "frequency": frequency, "status": "active",
            "start_on": start.isoformat(), "next_due_on": start.isoformat(),
            "end_on": end.isoformat() if end else None,
            "fulfillment": fulfillment, "delivery_zone_id": delivery_zone_id,
            "recipient_name": d.validate_text(recipient_name,
                                              "recipient_name",
                                              max_length=200),
            "recipient_address": d.validate_text(recipient_address,
                                                 "recipient_address",
                                                 max_length=500),
            "card_message": d.validate_text(card_message, "card_message",
                                            max_length=1000),
            "notes": d.validate_text(notes, "notes"),
        }
        with self.store.transaction():
            customer = _row(self.store, "customers", customer_id,
                            "customer")
            if not customer["active"]:
                raise ConflictError(
                    f"Customer {customer_id} ({customer['name']}) is "
                    "inactive; new subscriptions are blocked.")
            arrangement = _row(self.store, "arrangements",
                               arrangement_id, "arrangement")
            if not arrangement["active"]:
                raise ConflictError(
                    f"Arrangement {arrangement_id} "
                    f"({arrangement['name']}) is inactive and cannot "
                    "be subscribed to.")
            if delivery_zone_id is not None:
                zone = self.get_delivery_zone(delivery_zone_id)
                if not zone["active"]:
                    raise ConflictError(
                        f"Delivery zone {delivery_zone_id} "
                        f"({zone['name']}) is inactive.")
            subscription_id = self._insert("subscriptions", values)
        return self.get_subscription(subscription_id)

    def get_subscription(self, subscription_id) -> dict:
        row = _row(self.store, "subscriptions", subscription_id,
                   "subscription")
        row["customer_name"] = self.store.query_one(
            "SELECT name FROM customers WHERE id = ?",
            (row["customer_id"],))["name"]
        row["arrangement_name"] = self.store.query_one(
            "SELECT name FROM arrangements WHERE id = ?",
            (row["arrangement_id"],))["name"]
        return row

    def list_subscriptions(self, *, status=None,
                           customer_id=None) -> list[dict]:
        sql = "SELECT id FROM subscriptions WHERE 1 = 1"
        params: list = []
        if status is not None:
            sql += " AND status = ?"
            params.append(d.validate_choice(status, "status",
                                            d.SUBSCRIPTION_STATUSES))
        if customer_id is not None:
            sql += " AND customer_id = ?"
            params.append(d.validate_id(customer_id, "customer_id"))
        return [self.get_subscription(row["id"])
                for row in self.store.query(
                    sql + " ORDER BY next_due_on, id", params)]

    def set_subscription_status(self, subscription_id, status) -> dict:
        status = d.validate_choice(status, "status",
                                   d.SUBSCRIPTION_STATUSES)
        with self.store.transaction():
            sub = _row(self.store, "subscriptions", subscription_id,
                       "subscription")
            if sub["status"] == "cancelled" and status != "cancelled":
                raise ConflictError(
                    "A cancelled subscription cannot be revived.")
            self._update("subscriptions", subscription_id,
                         {"status": status})
        return self.get_subscription(subscription_id)

    def due_subscriptions(self, *, on=None) -> list[dict]:
        day = d.parse_date(on) if on is not None else date.today()
        return [sub for sub in self.list_subscriptions(status="active")
                if sub["next_due_on"] <= day.isoformat()
                and (sub["end_on"] is None or sub["next_due_on"] <= sub["end_on"])]

    def generate_subscription_orders(self, *, until=None,
                                     scheduled_time="10:00") -> dict:
        """Create confirmed orders for every due subscription date.

        Idempotent: (subscription_id, due date) is unique on orders,
        and next_due_on advances past every generated date, so
        re-running for the same window creates nothing twice.
        Monthly subscriptions keep their start-date anchor day
        (Jan 31 -> Feb 28 -> Mar 31).

        Each due date is its own transaction: one failing
        subscription (e.g. below its delivery-zone minimum, over
        its credit limit, deactivated customer/arrangement) is
        reported in ``failures`` and skipped for this run without
        blocking or rolling back the others, and its next_due_on
        stays on the failed date so the problem is visible and can
        be fixed and retried - it never loops inside a run.
        """
        horizon = d.parse_date(until) if until is not None else date.today()
        time_text = d.parse_time_of_day(scheduled_time, "scheduled_time")
        hour, minute = (int(part) for part in time_text.split(":"))
        created_ids = []
        failures = []
        for sub in self.list_subscriptions(status="active"):
            anchor_day = d.parse_date(sub["start_on"]).day
            guard = 0
            while True:
                current = self.get_subscription(sub["id"])
                if current["status"] != "active":
                    break
                due = d.parse_date(current["next_due_on"])
                if due > horizon or (current["end_on"] is not None
                                     and due > d.parse_date(
                                         current["end_on"])):
                    break
                guard += 1
                if guard > 1000:
                    failures.append({
                        "subscription_id": sub["id"],
                        "due_on": due.isoformat(),
                        "error": "would generate over 1000 orders; "
                                 "narrow the window."})
                    break
                try:
                    with self.store.transaction():
                        existing = self.store.query_one(
                            "SELECT id FROM orders "
                            "WHERE subscription_id = ? "
                            "AND subscription_due_on = ?",
                            (sub["id"], due.isoformat()))
                        if existing is None:
                            order = self.create_order(
                                sub["customer_id"],
                                [{"arrangement_id": sub["arrangement_id"],
                                  "qty": sub["qty"]}],
                                scheduled_at=datetime.combine(
                                    due, time(hour, minute)),
                                kind="subscription",
                                fulfillment=sub["fulfillment"],
                                delivery_zone_id=sub["delivery_zone_id"],
                                recipient_name=sub["recipient_name"],
                                recipient_address=sub["recipient_address"],
                                card_message=sub["card_message"],
                                deposit_percent=0,
                                subscription_id=sub["id"],
                                subscription_due_on=due.isoformat(),
                                notes=f"subscription {sub['id']}")
                            self.transition_order(order["id"], "confirmed")
                            created_ids.append(order["id"])
                        next_due = d.next_subscription_date(
                            due, sub["frequency"], anchor_day=anchor_day)
                        self._update("subscriptions", sub["id"],
                                     {"next_due_on": next_due.isoformat()})
                except FloristError as exc:
                    failures.append({
                        "subscription_id": sub["id"],
                        "due_on": due.isoformat(),
                        "error": str(exc)})
                    break
        return {"until": horizon.isoformat(),
                "created_order_ids": created_ids,
                "created": len(created_ids),
                "failures": failures,
                "failed": len(failures)}

    # -- POS sales ----------------------------------------------------------
    def create_sale(self, lines, *, customer_id=None, sold_on=None,
                    consume_stock=True, payment_cents=None,
                    payment_method="cash", notes="") -> dict:
        """POS-lite sale. Arrangement lines consume recipe stems FEFO
        (atomically) unless ``consume_stock`` is False (e.g. selling
        a pre-made arrangement whose stems were already consumed).
        """
        day = d.parse_date(sold_on) if sold_on is not None else date.today()
        with self.store.transaction():
            customer = None
            if customer_id is not None:
                customer = _row(self.store, "customers", customer_id,
                                "customer")
                if not customer["active"]:
                    raise ConflictError(
                        f"Customer {customer_id} ({customer['name']}) "
                        "is inactive; new sales are blocked.")
            normalized = self._normalize_lines(lines, customer)
            totals = d.totals_from_lines(
                [(l["qty"], l["unit_price_cents"], l["discount_percent"])
                 for l in normalized])
            if customer is not None:
                # Any unpaid part of a corporate sale is credit and
                # must fit the limit (cash-only accounts pay in full).
                paid_now = (0 if payment_cents is None else
                            d.validate_cents(payment_cents,
                                             "payment_cents"))
                self.check_credit(
                    customer,
                    max(0, totals["gross_cents"] - paid_now))
            sale_id = self._insert("sales", {
                "customer_id": customer_id, "sold_on": day.isoformat(),
                "status": "completed",
                "subtotal_cents": totals["subtotal_cents"],
                "discount_cents": totals["discount_cents"],
                "net_cents": totals["net_cents"],
                "vat_cents": totals["vat_cents"],
                "gross_cents": totals["gross_cents"],
                "notes": d.validate_text(notes, "notes"),
            })
            for line in normalized:
                self._insert("sale_lines", {"sale_id": sale_id, **line})
            if consume_stock:
                requirements: dict[int, int] = {}
                for line in normalized:
                    if line["arrangement_id"] is None:
                        continue
                    for recipe in self.store.query(
                            "SELECT variety_id, stems FROM recipe_lines "
                            "WHERE arrangement_id = ?",
                            (line["arrangement_id"],)):
                        requirements[recipe["variety_id"]] = (
                            requirements.get(recipe["variety_id"], 0)
                            + recipe["stems"] * line["qty"])
                for variety_id, needed in sorted(requirements.items()):
                    self._consume_fefo(
                        variety_id, needed, on=day, kind="sale",
                        reason=f"sale {sale_id}", ref_type="sale",
                        ref_id=sale_id)
            if payment_cents is not None:
                self.record_payment("sale", sale_id, payment_cents,
                                    method=payment_method, paid_on=day)
        return self.get_sale(sale_id)

    def get_sale(self, sale_id) -> dict:
        row = _row(self.store, "sales", sale_id, "sale")
        row["lines"] = self.store.query(
            "SELECT * FROM sale_lines WHERE sale_id = ? ORDER BY id",
            (sale_id,))
        row["paid_cents"] = self._paid_cents("sale", sale_id)
        row["balance_cents"] = (0 if row["status"] == "void"
                                else row["gross_cents"] - row["paid_cents"])
        return row

    def list_sales(self, *, since=None, until=None,
                   customer_id=None) -> list[dict]:
        sql = "SELECT id FROM sales WHERE 1 = 1"
        params: list = []
        if since is not None:
            sql += " AND sold_on >= ?"
            params.append(d.parse_date(since).isoformat())
        if until is not None:
            sql += " AND sold_on <= ?"
            params.append(d.parse_date(until).isoformat())
        if customer_id is not None:
            sql += " AND customer_id = ?"
            params.append(d.validate_id(customer_id, "customer_id"))
        return [self.get_sale(row["id"]) for row in self.store.query(
            sql + " ORDER BY sold_on, id", params)]

    def void_sale(self, sale_id) -> dict:
        """Void a sale. Stock is not restored (flowers already left);
        record waste/adjustments separately if stems come back.
        Like invoices, a sale with money taken must be refunded
        first (sale-pay --kind refund), so cash never disappears
        into a void record."""
        with self.store.transaction():
            sale = _row(self.store, "sales", sale_id, "sale")
            if sale["status"] == "void":
                raise ConflictError(f"Sale {sale_id} is already void.")
            if self._paid_cents("sale", sale_id):
                raise ConflictError(
                    "Sale has payments; refund them before voiding.")
            self._update("sales", sale_id, {"status": "void"})
        return self.get_sale(sale_id)

    # -- invoices -------------------------------------------------------------
    def create_invoice(self, customer_id, lines=None, *, order_id=None,
                       issued_on=None, due_on=None, notes="") -> dict:
        """Invoice a customer, optionally from an order's lines.

        Corporate accounts are credit-checked on the *additional*
        balance only: invoicing an order never double-counts it
        (the order itself is excluded from outstanding for the
        check), and payments already made on the order carry over
        by linkage, so a fully paid order produces a paid invoice
        with zero balance. When invoicing an order, its delivery
        fee becomes an explicit line so the invoice gross equals
        the order gross.
        """
        issued = (d.parse_date(issued_on) if issued_on is not None
                  else date.today())
        with self.store.transaction():
            customer = _row(self.store, "customers", customer_id, "customer")
            if order_id is not None:
                order = self.get_order(order_id)
                if order["customer_id"] != customer_id:
                    raise ValidationError(
                        "Order belongs to a different customer.")
                if order["status"] in ("draft", "cancelled"):
                    raise ConflictError(
                        f"Order {order_id} is {order['status']} and "
                        "cannot be invoiced.")
                existing = self.store.query_one(
                    "SELECT id FROM invoices WHERE order_id = ? "
                    "AND status != 'void'", (order_id,))
                if existing:
                    raise ConflictError(
                        f"Order {order_id} already has invoice "
                        f"{existing['id']}.")
                if lines is None:
                    lines = [{
                        "arrangement_id": line["arrangement_id"],
                        "description": line["description"],
                        "qty": line["qty"],
                        "unit_price_cents": line["unit_price_cents"],
                        "discount_percent": line["discount_percent"],
                    } for line in order["lines"]]
                    if order["delivery_fee_cents"]:
                        lines.append({
                            "description": "Delivery fee", "qty": 1,
                            "unit_price_cents": order["delivery_fee_cents"],
                            "discount_percent": 0})
            if lines is None:
                raise ValidationError(
                    "lines are required when no order_id is given.")
            normalized = self._normalize_lines(
                lines, customer,
                allow_inactive_arrangements=order_id is not None)
            totals = d.totals_from_lines(
                [(l["qty"], l["unit_price_cents"], l["discount_percent"])
                 for l in normalized])
            carried_paid = (self._paid_cents("order", order_id)
                            if order_id is not None else 0)
            self.check_credit(
                customer,
                max(0, totals["gross_cents"] - carried_paid),
                exclude_order_id=order_id)
            due = (d.parse_date(due_on) if due_on is not None
                   else d.add_days(issued, customer["payment_terms_days"]))
            if due < issued:
                raise ValidationError("due_on must not be before issued_on.")
            invoice_id = self._insert("invoices", {
                "customer_id": customer_id, "order_id": order_id,
                "issued_on": issued.isoformat(), "due_on": due.isoformat(),
                "status": ("paid" if carried_paid >= totals["gross_cents"]
                           else "open"),
                "subtotal_cents": totals["subtotal_cents"],
                "discount_cents": totals["discount_cents"],
                "net_cents": totals["net_cents"],
                "vat_cents": totals["vat_cents"],
                "gross_cents": totals["gross_cents"],
                "notes": d.validate_text(notes, "notes"),
            })
            for line in normalized:
                self._insert("invoice_lines",
                             {"invoice_id": invoice_id, **line})
        return self.get_invoice(invoice_id)

    def get_invoice(self, invoice_id) -> dict:
        row = _row(self.store, "invoices", invoice_id, "invoice")
        row["lines"] = self.store.query(
            "SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY id",
            (invoice_id,))
        row["customer_name"] = self.store.query_one(
            "SELECT name FROM customers WHERE id = ?",
            (row["customer_id"],))["name"]
        row["paid_cents"] = self._invoice_paid_cents(row)
        row["balance_cents"] = (0 if row["status"] == "void"
                                else row["gross_cents"] - row["paid_cents"])
        return row

    def list_invoices(self, *, status=None, customer_id=None) -> list[dict]:
        sql = "SELECT id FROM invoices WHERE 1 = 1"
        params: list = []
        if status is not None:
            sql += " AND status = ?"
            params.append(d.validate_choice(status, "status",
                                            d.INVOICE_STATUSES))
        if customer_id is not None:
            sql += " AND customer_id = ?"
            params.append(d.validate_id(customer_id, "customer_id"))
        return [self.get_invoice(row["id"]) for row in self.store.query(
            sql + " ORDER BY due_on, id", params)]

    def void_invoice(self, invoice_id) -> dict:
        with self.store.transaction():
            invoice = self.get_invoice(invoice_id)
            if invoice["status"] == "void":
                raise ConflictError(f"Invoice {invoice_id} is already void.")
            # Payments carried from the source order stay on the
            # order and do not block voiding; money recorded on the
            # invoice itself (net of its refunds) must be refunded
            # first.
            if self._paid_cents("invoice", invoice_id):
                raise ConflictError(
                    "Invoice has payments; refund them before voiding.")
            self._update("invoices", invoice_id, {"status": "void"})
        return self.get_invoice(invoice_id)

    def arrears(self, *, on=None) -> list[dict]:
        """All unpaid balances with aging buckets, oldest first.

        Covers open invoices (due_on), unpaid completed POS sales
        (due sold_on + the customer's payment terms; immediately for
        retail), and unpaid cancellation fees on cancelled orders
        (due on the cancellation date) - nothing owed is invisible.
        Each row carries ``kind`` (invoice/sale/order) and
        ``entity_id``; invoice rows also keep ``invoice_id``.
        """
        day = d.parse_date(on) if on is not None else date.today()
        rows = []

        def add(kind, entity_id, customer_id, customer_name, issued,
                due, gross, paid):
            balance = gross - paid
            if balance <= 0:
                return
            days_overdue = (day - due).days
            rows.append({
                "kind": kind,
                "entity_id": entity_id,
                "invoice_id": entity_id if kind == "invoice" else None,
                "sale_id": entity_id if kind == "sale" else None,
                "order_id": entity_id if kind == "order" else None,
                "customer_id": customer_id,
                "customer_name": customer_name,
                "issued_on": issued.isoformat(),
                "due_on": due.isoformat(),
                "gross_cents": gross,
                "paid_cents": paid,
                "balance_cents": balance,
                "days_overdue": days_overdue,
                "bucket": d.aging_bucket(days_overdue),
            })

        for invoice in self.list_invoices(status="open"):
            add("invoice", invoice["id"], invoice["customer_id"],
                invoice["customer_name"],
                d.parse_date(invoice["issued_on"]),
                d.parse_date(invoice["due_on"]),
                invoice["gross_cents"], invoice["paid_cents"])
        for sale in self.store.query(
                "SELECT s.*, c.name AS customer_name, c.kind AS "
                "customer_kind, c.payment_terms_days AS terms "
                "FROM sales s "
                "JOIN customers c ON c.id = s.customer_id "
                "WHERE s.status = 'completed'"):
            sold = d.parse_date(sale["sold_on"])
            add("sale", sale["id"], sale["customer_id"],
                sale["customer_name"], sold,
                d.add_days(sold, sale["terms"]
                           if sale["customer_kind"] == "corporate"
                           else 0),
                sale["gross_cents"],
                self._paid_cents("sale", sale["id"]))
        for order in self.store.query(
                "SELECT o.*, c.name AS customer_name FROM orders o "
                "JOIN customers c ON c.id = o.customer_id "
                "WHERE o.status = 'cancelled' "
                "AND o.cancellation_fee_cents > 0"):
            if self._open_invoice_for_order(order["id"]):
                continue  # counted via the invoice
            cancelled = (d.parse_datetime(order["cancelled_at"]).date()
                         if order["cancelled_at"]
                         else d.parse_datetime(
                             order["scheduled_at"]).date())
            add("order", order["id"], order["customer_id"],
                order["customer_name"], cancelled, cancelled,
                order["cancellation_fee_cents"],
                self._paid_cents("order", order["id"]))
        rows.sort(key=lambda r: (-r["days_overdue"], r["kind"],
                                 r["entity_id"]))
        return rows
