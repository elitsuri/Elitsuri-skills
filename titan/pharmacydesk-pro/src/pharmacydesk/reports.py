"""Read-only operational reports for PharmacyDesk Pro.

All money values are integer cents. Dates are ISO ``YYYY-MM-DD`` strings.
Reports never mutate the database.

Definitions used consistently across reports:

* *Sellable* stock is quantity on hand in ``active`` batches whose expiry
  date is on or after the report date, belonging to active products.
  A batch expiring on the report date is still sellable that day.
* Inventory/expiry value uses the batch cost, falling back to the product
  cost when the batch cost is zero.
* Expiry alerts cover ``active`` and ``quarantined`` batches with stock on
  hand; recalled batches are already handled through the recall workflow.
* Arrears are completed sales whose non-voided payments total less than
  the sale total.
* Every money value is integer cents and its key ends in ``_cents``;
  there are no bare-name money aliases that could be read as dollars.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import re as _re

try:  # pragma: no cover - exercised once the full package is assembled
    from .errors import ValidationError
except Exception:  # pragma: no cover - standalone fallback
    class ValidationError(Exception):
        """Raised when report parameters are invalid."""


try:  # pragma: no cover - exercised once the full package is assembled
    from .domain import (
        MOVEMENT_TYPES,
        PRESCRIPTION_STATUSES,
        add_days,
        days_between,
        expiry_state,
        today_iso,
        validate_date,
    )
except Exception:  # pragma: no cover - standalone fallback
    MOVEMENT_TYPES = (
        "receive", "sale", "dispense", "adjustment",
        "return", "recall", "quarantine", "count",
    )
    PRESCRIPTION_STATUSES = (
        "active", "partially_dispensed", "dispensed", "expired", "cancelled",
    )

    def validate_date(value, field="date"):
        if not isinstance(value, str) or not _re.match(
                r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", value):
            raise ValidationError(f"{field} must be a YYYY-MM-DD date")
        try:
            parsed = _dt.date.fromisoformat(value)
        except ValueError:
            raise ValidationError(f"{field} must be a YYYY-MM-DD date") from None
        if parsed.isoformat() != value or not 2000 <= parsed.year <= 2100:
            raise ValidationError(f"{field} must be a YYYY-MM-DD date")
        return value

    def today_iso():
        return _dt.date.today().isoformat()

    def add_days(date, days):
        return (_dt.date.fromisoformat(date) + _dt.timedelta(days=days)).isoformat()

    def days_between(a, b):
        return (_dt.date.fromisoformat(b) - _dt.date.fromisoformat(a)).days

    def expiry_state(expiry_date, on_date, warn_days=90):
        if expiry_date < on_date:
            return "expired"
        if expiry_date <= add_days(on_date, warn_days):
            return "expiring"
        return "ok"


__all__ = ["Reports", "ValidationError"]


def _row_to_dict(row, columns):
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    try:
        return dict(row)  # sqlite3.Row
    except (TypeError, ValueError):
        return dict(zip(columns, row))


def _query(store, sql, params, columns):
    """Run a read query through the Store helpers, with a conn fallback."""
    all_fn = getattr(store, "all", None)
    if callable(all_fn):
        try:
            rows = all_fn(sql, params)
        except TypeError:
            rows = all_fn(sql)
        return [_row_to_dict(row, columns) for row in rows]
    conn = getattr(store, "conn", None) or getattr(store, "connection", None)
    if conn is None:
        raise ValidationError("store does not provide a query interface")
    cursor = conn.execute(sql, params)
    return [_row_to_dict(row, columns) for row in cursor.fetchall()]


def _scalar(store, sql, params=()):
    rows = _query(store, sql, params, ("value",))
    if not rows:
        return 0
    value = next(iter(rows[0].values()), 0)
    return 0 if value is None else value


class Reports:
    """Read-only reports bound to a :class:`~pharmacydesk.store.Store`."""

    def __init__(self, store):
        if store is None:
            raise ValidationError("store is required")
        self.store = store

    # -- helpers ---------------------------------------------------------
    def _lock(self):
        lock = getattr(self.store, "lock", None)
        return lock if lock is not None else contextlib.nullcontext()

    def _on_date(self, on_date):
        if on_date is None:
            return today_iso()
        return validate_date(on_date, "on_date")

    def _warn_days(self, warn_days):
        if warn_days is None:
            raw = _scalar(
                self.store,
                "SELECT value FROM settings WHERE key = 'expiry_warn_days'",
            )
            try:
                warn_days = int(raw)
            except (TypeError, ValueError):
                warn_days = 90
        if isinstance(warn_days, bool) or not isinstance(warn_days, int):
            raise ValidationError("warn_days must be an integer")
        if not 0 <= warn_days <= 3650:
            raise ValidationError("warn_days must be between 0 and 3650")
        return warn_days

    def _range(self, from_date, to_date):
        start = validate_date(from_date, "from_date")
        end = validate_date(to_date, "to_date")
        if end < start:
            raise ValidationError("to_date must not be before from_date")
        return start, end

    # -- dashboard -------------------------------------------------------
    def dashboard(self, on_date=None):
        """Headline numbers for ``on_date`` (default: today)."""
        with self._lock():
            on = self._on_date(on_date)
            warn = self._warn_days(None)
            warn_until = add_days(on, warn)
            store = self.store
            sellable_units = _scalar(store, """
                SELECT COALESCE(SUM(b.quantity_on_hand), 0)
                FROM batches b JOIN products p ON p.id = b.product_id
                WHERE b.status = 'active' AND p.active = 1
                  AND b.expiry_date >= ? AND b.received_date <= ?""", (on, on))
            inventory_value = _scalar(store, """
                SELECT COALESCE(SUM(b.quantity_on_hand *
                    CASE WHEN b.cost_cents > 0 THEN b.cost_cents
                         ELSE p.cost_cents END), 0)
                FROM batches b JOIN products p ON p.id = b.product_id
                WHERE b.status = 'active' AND p.active = 1
                  AND b.expiry_date >= ? AND b.received_date <= ?""", (on, on))
            expiring = _scalar(store, """
                SELECT COUNT(*) FROM batches
                WHERE quantity_on_hand > 0
                  AND status IN ('active', 'quarantined')
                  AND expiry_date >= ? AND expiry_date <= ?""",
                (on, warn_until))
            expired = _scalar(store, """
                SELECT COUNT(*) FROM batches
                WHERE quantity_on_hand > 0
                  AND status IN ('active', 'quarantined')
                  AND expiry_date < ?""", (on,))
            arrears = _scalar(store, """
                SELECT COALESCE(SUM(balance), 0) FROM (
                    SELECT s.total_cents - COALESCE((
                        SELECT SUM(p.amount_cents) FROM payments p
                        WHERE p.sale_id = s.id AND p.voided = 0), 0) AS balance
                    FROM sales s WHERE s.status = 'completed')
                WHERE balance > 0""")
            return {
                "on_date": on,
                "products_active": _scalar(
                    store, "SELECT COUNT(*) FROM products WHERE active = 1"),
                "sellable_units": int(sellable_units),
                "inventory_value_cents": int(inventory_value),
                "low_stock_count": len(self.low_stock(on)),
                "expiring_soon_count": int(expiring),
                "expired_batches": int(expired),
                "open_recalls": _scalar(
                    store, "SELECT COUNT(*) FROM recalls WHERE status = 'open'"),
                "prescriptions_active": _scalar(store, """
                    SELECT COUNT(*) FROM prescriptions
                    WHERE status IN ('active', 'partially_dispensed')"""),
                "sales_today_cents": int(_scalar(store, """
                    SELECT COALESCE(SUM(total_cents), 0) FROM sales
                    WHERE status = 'completed' AND sale_date = ?""", (on,))),
                "sales_month_cents": int(_scalar(store, """
                    SELECT COALESCE(SUM(total_cents), 0) FROM sales
                    WHERE status = 'completed'
                      AND substr(sale_date, 1, 7) = ?""", (on[:7],))),
                "arrears_cents": int(arrears),
                "open_pos": _scalar(store, """
                    SELECT COUNT(*) FROM purchase_orders
                    WHERE status IN ('draft', 'ordered', 'partially_received')"""),
            }

    # -- stock -----------------------------------------------------------
    def low_stock(self, on_date=None):
        """Active products at/below reorder point (reorder point > 0)."""
        with self._lock():
            on = self._on_date(on_date)
            rows = _query(self.store, """
                SELECT p.id AS product_id, p.sku AS sku, p.name AS name,
                       p.category AS category,
                       p.reorder_point AS reorder_point,
                       COALESCE(SUM(CASE
                           WHEN b.status = 'active' AND b.expiry_date >= ?
                                AND b.received_date <= ?
                           THEN b.quantity_on_hand ELSE 0 END), 0) AS sellable
                FROM products p
                LEFT JOIN batches b ON b.product_id = p.id
                WHERE p.active = 1 AND p.reorder_point > 0
                GROUP BY p.id
                HAVING sellable <= p.reorder_point
                ORDER BY (sellable - p.reorder_point) ASC, p.sku ASC""",
                (on, on),
                ("product_id", "sku", "name", "category",
                 "reorder_point", "sellable"))
            result = []
            for row in rows:
                sellable = int(row["sellable"])
                reorder = int(row["reorder_point"])
                result.append({
                    "id": row["product_id"],
                    "product_id": row["product_id"],
                    "sku": row["sku"],
                    "name": row["name"],
                    "category": row["category"],
                    "sellable": sellable,
                    "reorder_point": reorder,
                    "suggested_order": max(reorder * 2 - sellable, reorder),
                })
            return result

    def expiry_report(self, on_date=None, warn_days=None):
        """Expired/expiring batches with stock, soonest expiry first."""
        with self._lock():
            on = self._on_date(on_date)
            warn = self._warn_days(warn_days)
            until = add_days(on, warn)
            rows = _query(self.store, """
                SELECT b.id AS batch_id, b.product_id AS product_id,
                       p.sku AS sku, p.name AS name, b.lot AS lot,
                       b.expiry_date AS expiry_date,
                       b.quantity_on_hand AS quantity_on_hand,
                       b.status AS status,
                       b.quantity_on_hand *
                           CASE WHEN b.cost_cents > 0 THEN b.cost_cents
                                ELSE p.cost_cents END AS value_cents
                FROM batches b JOIN products p ON p.id = b.product_id
                WHERE b.quantity_on_hand > 0
                  AND b.status IN ('active', 'quarantined')
                  AND b.expiry_date <= ?
                ORDER BY b.expiry_date ASC, b.id ASC""",
                (until,),
                ("batch_id", "product_id", "sku", "name", "lot",
                 "expiry_date", "quantity_on_hand", "status", "value_cents"))
            result = []
            for row in rows:
                qty = int(row["quantity_on_hand"])
                result.append({
                    "id": row["batch_id"],
                    "batch_id": row["batch_id"],
                    "product_id": row["product_id"],
                    "sku": row["sku"],
                    "name": row["name"],
                    "product_name": row["name"],
                    "lot": row["lot"],
                    "expiry_date": row["expiry_date"],
                    "expiry": row["expiry_date"],
                    "quantity_on_hand": qty,
                    "quantity": qty,
                    "qty": qty,
                    "status": row["status"],
                    "state": expiry_state(row["expiry_date"], on, warn),
                    "days_until_expiry": days_between(on, row["expiry_date"]),
                    "value_cents": int(row["value_cents"]),
                })
            return result

    # -- sales -----------------------------------------------------------
    def sales_report(self, from_date, to_date):
        """Completed-sales totals for an inclusive date range."""
        with self._lock():
            start, end = self._range(from_date, to_date)
            store = self.store
            totals = _query(store, """
                SELECT COUNT(*) AS count,
                       COALESCE(SUM(subtotal_cents), 0) AS subtotal_cents,
                       COALESCE(SUM(tax_cents), 0) AS tax_cents,
                       COALESCE(SUM(total_cents), 0) AS total_cents
                FROM sales
                WHERE status = 'completed'
                  AND sale_date >= ? AND sale_date <= ?""",
                (start, end),
                ("count", "subtotal_cents", "tax_cents", "total_cents"))[0]
            collected = int(_scalar(store, """
                SELECT COALESCE(SUM(p.amount_cents), 0)
                FROM payments p JOIN sales s ON s.id = p.sale_id
                WHERE p.voided = 0 AND s.status = 'completed'
                  AND p.paid_date >= ? AND p.paid_date <= ?""",
                (start, end)))
            by_category = []
            for row in _query(store, """
                    SELECT p.category AS category,
                           COALESCE(SUM(si.quantity), 0) AS quantity,
                           COALESCE(SUM(si.line_total_cents), 0) AS revenue_cents
                    FROM sale_items si
                    JOIN sales s ON s.id = si.sale_id
                    JOIN products p ON p.id = si.product_id
                    WHERE s.status = 'completed'
                      AND s.sale_date >= ? AND s.sale_date <= ?
                    GROUP BY p.category
                    ORDER BY revenue_cents DESC, p.category ASC""",
                    (start, end), ("category", "quantity", "revenue_cents")):
                by_category.append({
                    "category": row["category"],
                    "quantity": int(row["quantity"]),
                    "qty": int(row["quantity"]),
                    "revenue_cents": int(row["revenue_cents"]),
                })
            top_products = []
            for row in _query(store, """
                    SELECT p.id AS product_id, p.sku AS sku, p.name AS name,
                           COALESCE(SUM(si.quantity), 0) AS quantity,
                           COALESCE(SUM(si.line_total_cents), 0) AS revenue_cents
                    FROM sale_items si
                    JOIN sales s ON s.id = si.sale_id
                    JOIN products p ON p.id = si.product_id
                    WHERE s.status = 'completed'
                      AND s.sale_date >= ? AND s.sale_date <= ?
                    GROUP BY p.id
                    ORDER BY quantity DESC, revenue_cents DESC, p.sku ASC
                    LIMIT 10""",
                    (start, end),
                    ("product_id", "sku", "name", "quantity", "revenue_cents")):
                top_products.append({
                    "id": row["product_id"],
                    "product_id": row["product_id"],
                    "sku": row["sku"],
                    "name": row["name"],
                    "quantity": int(row["quantity"]),
                    "qty": int(row["quantity"]),
                    "revenue_cents": int(row["revenue_cents"]),
                })
            return {
                "from_date": start,
                "to_date": end,
                "count": int(totals["count"]),
                "subtotal_cents": int(totals["subtotal_cents"]),
                "tax_cents": int(totals["tax_cents"]),
                "total_cents": int(totals["total_cents"]),
                "payments_collected_cents": collected,
                "by_category": by_category,
                "top_products": top_products,
            }

    def arrears(self, on_date=None):
        """Completed sales with an outstanding balance, oldest first."""
        with self._lock():
            on = self._on_date(on_date)
            rows = _query(self.store, """
                SELECT s.id AS sale_id, s.customer_id AS customer_id,
                       COALESCE(c.full_name, '') AS customer,
                       s.sale_date AS sale_date,
                       s.total_cents AS total_cents,
                       COALESCE((SELECT SUM(p.amount_cents) FROM payments p
                                 WHERE p.sale_id = s.id AND p.voided = 0), 0)
                           AS paid_cents
                FROM sales s
                LEFT JOIN customers c ON c.id = s.customer_id
                WHERE s.status = 'completed'
                ORDER BY s.sale_date ASC, s.id ASC""",
                (),
                ("sale_id", "customer_id", "customer", "sale_date",
                 "total_cents", "paid_cents"))
            result = []
            for row in rows:
                total = int(row["total_cents"])
                paid = int(row["paid_cents"])
                balance = total - paid
                if balance <= 0:
                    continue
                result.append({
                    "id": row["sale_id"],
                    "sale_id": row["sale_id"],
                    "customer_id": row["customer_id"],
                    "customer": row["customer"],
                    "customer_name": row["customer"],
                    "sale_date": row["sale_date"],
                    "date": row["sale_date"],
                    "total_cents": total,
                    "paid_cents": paid,
                    "balance_cents": balance,
                    "age_days": days_between(row["sale_date"], on),
                })
            return result

    # -- prescriptions ---------------------------------------------------
    def prescription_report(self, on_date=None):
        """Status counts, prescriptions expiring in 30 days, refillable."""
        with self._lock():
            on = self._on_date(on_date)
            until = add_days(on, 30)
            counts = {status: 0 for status in PRESCRIPTION_STATUSES}
            for row in _query(self.store, """
                    SELECT status AS status, COUNT(*) AS count
                    FROM prescriptions GROUP BY status""",
                    (), ("status", "count")):
                counts[row["status"]] = int(row["count"])
            columns = ("prescription_id", "customer_id", "customer",
                       "prescriber", "issued_date", "valid_until", "status")
            expiring = []
            for row in _query(self.store, """
                    SELECT rx.id AS prescription_id,
                           rx.customer_id AS customer_id,
                           COALESCE(c.full_name, '') AS customer,
                           rx.prescriber AS prescriber,
                           rx.issued_date AS issued_date,
                           rx.valid_until AS valid_until,
                           rx.status AS status
                    FROM prescriptions rx
                    LEFT JOIN customers c ON c.id = rx.customer_id
                    WHERE rx.status IN ('active', 'partially_dispensed')
                      AND rx.valid_until >= ? AND rx.valid_until <= ?
                    ORDER BY rx.valid_until ASC, rx.id ASC""",
                    (on, until), columns):
                expiring.append(self._prescription_row(row, on))
            refillable = []
            for row in _query(self.store, """
                    SELECT rx.id AS prescription_id,
                           rx.customer_id AS customer_id,
                           COALESCE(c.full_name, '') AS customer,
                           rx.prescriber AS prescriber,
                           rx.issued_date AS issued_date,
                           rx.valid_until AS valid_until,
                           rx.status AS status,
                           COALESCE(SUM(CASE
                               WHEN pi.refills_allowed > pi.refills_used
                               THEN pi.refills_allowed - pi.refills_used
                               ELSE 0 END), 0) AS refills_remaining,
                           COUNT(pi.id) AS item_count
                    FROM prescriptions rx
                    LEFT JOIN customers c ON c.id = rx.customer_id
                    JOIN prescription_items pi
                      ON pi.prescription_id = rx.id
                    WHERE rx.status = 'dispensed'
                    GROUP BY rx.id
                    HAVING refills_remaining > 0
                    ORDER BY rx.valid_until ASC, rx.id ASC""",
                    (), columns + ("refills_remaining", "item_count")):
                entry = self._prescription_row(row, on)
                entry["refills_remaining"] = int(row["refills_remaining"])
                entry["item_count"] = int(row["item_count"])
                refillable.append(entry)
            return {
                "on_date": on,
                "counts_by_status": counts,
                "counts": dict(counts),
                "total": sum(counts.values()),
                "expiring_soon": expiring,
                "expiring_within_30_days": list(expiring),
                "refillable": refillable,
            }

    @staticmethod
    def _prescription_row(row, on):
        return {
            "id": row["prescription_id"],
            "prescription_id": row["prescription_id"],
            "customer_id": row["customer_id"],
            "customer": row["customer"],
            "customer_name": row["customer"],
            "prescriber": row["prescriber"],
            "issued_date": row["issued_date"],
            "valid_until": row["valid_until"],
            "status": row["status"],
            "days_until_expiry": days_between(on, row["valid_until"]),
        }

    # -- suppliers / movements -------------------------------------------
    def supplier_report(self):
        """Per-supplier PO count, ordered value and received units.

        ``ordered_value_cents`` sums purchase orders that were actually
        placed (ordered / partially received / received); drafts and
        cancelled orders are excluded from the value but included in
        ``po_count``.
        """
        with self._lock():
            rows = _query(self.store, """
                SELECT s.id AS supplier_id, s.name AS name,
                       s.active AS active,
                       (SELECT COUNT(*) FROM purchase_orders po
                        WHERE po.supplier_id = s.id) AS po_count,
                       (SELECT COALESCE(SUM(po.total_cents), 0)
                        FROM purchase_orders po
                        WHERE po.supplier_id = s.id
                          AND po.status IN ('ordered', 'partially_received',
                                            'received'))
                           AS ordered_value_cents,
                       (SELECT COUNT(*) FROM purchase_orders po
                        WHERE po.supplier_id = s.id
                          AND po.status IN ('draft', 'ordered',
                                            'partially_received'))
                           AS open_pos,
                       (SELECT COALESCE(SUM(pi.quantity_received), 0)
                        FROM po_items pi
                        JOIN purchase_orders po ON po.id = pi.po_id
                        WHERE po.supplier_id = s.id) AS received_units
                FROM suppliers s
                ORDER BY s.name ASC, s.id ASC""",
                (),
                ("supplier_id", "name", "active", "po_count",
                 "ordered_value_cents", "open_pos", "received_units"))
            return [{
                "id": row["supplier_id"],
                "supplier_id": row["supplier_id"],
                "name": row["name"],
                "active": int(row["active"]),
                "po_count": int(row["po_count"]),
                "pos_count": int(row["po_count"]),
                "pos": int(row["po_count"]),
                "ordered_value_cents": int(row["ordered_value_cents"]),
                "open_pos": int(row["open_pos"]),
                "received_units": int(row["received_units"]),
            } for row in rows]

    def movement_report(self, from_date, to_date):
        """Stock-movement totals by type for an inclusive date range."""
        with self._lock():
            start, end = self._range(from_date, to_date)
            found = {}
            for row in _query(self.store, """
                    SELECT movement_type AS movement_type,
                           COUNT(*) AS count,
                           COALESCE(SUM(quantity_delta), 0) AS quantity_delta
                    FROM stock_movements
                    WHERE movement_date >= ? AND movement_date <= ?
                    GROUP BY movement_type""",
                    (start, end),
                    ("movement_type", "count", "quantity_delta")):
                found[row["movement_type"]] = row
            by_type = []
            totals = {}
            for movement_type in MOVEMENT_TYPES:
                row = found.get(movement_type, {})
                count = int(row.get("count", 0))
                delta = int(row.get("quantity_delta", 0))
                totals[movement_type] = delta
                by_type.append({
                    "movement_type": movement_type,
                    "type": movement_type,
                    "count": count,
                    "movements": count,
                    "quantity_delta": delta,
                    "net_quantity": delta,
                    "total_quantity": delta,
                })
            # Preserve any unexpected legacy types rather than hiding them.
            for movement_type, row in sorted(found.items()):
                if movement_type not in totals:
                    delta = int(row["quantity_delta"])
                    totals[movement_type] = delta
                    by_type.append({
                        "movement_type": movement_type,
                        "type": movement_type,
                        "count": int(row["count"]),
                        "movements": int(row["count"]),
                        "quantity_delta": delta,
                        "net_quantity": delta,
                        "total_quantity": delta,
                    })
            return {
                "from_date": start,
                "to_date": end,
                "by_type": by_type,
                "totals": totals,
                "total_movements": sum(e["count"] for e in by_type),
            }
