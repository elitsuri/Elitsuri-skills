"""StockDesk Pro business logic on top of ``Store``.

All functions accept ``store`` as the first parameter and work against the interface specified in the spec
(``docs/SPEC.md``). Money is always an integer in agorot, quantities are integers,
error messages are in Hebrew. There is no network here, no message sending, and no personal details —
 demo data is marked with the Hebrew prefix meaning "Demo —" only.

Implementation note on ``receive_po``/``adjust_stock``: all reading, validation,
and writing run inside a single ``store.transaction()`` from the start
(``BEGIN IMMEDIATE``), so that two concurrent receipts of the same order (even
from different connections/processes to the same file) queue up: the second sees
the updated balance and is rejected instead of duplicating inventory. The Store interface has no method
for updating ``qty_received``/``received_at``, therefore the receipt writes directly
via ``store.conn`` within that same locked transaction.
"""

from __future__ import annotations

import datetime

from .domain import PO_STATUSES, reorder_quantity, require_int, validate_date
from .errors import ConflictError, ValidationError

__all__ = [
    "receive_po",
    "record_sale",
    "adjust_stock",
    "low_stock",
    "reorder_plan",
    "valuation",
    "dead_stock",
    "po_totals",
    "seed_demo",
]


def _now_iso() -> str:
    """ISO UTC timestamp in seconds, like ``created_at`` in the Store spec."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _coerce_id(value: object, field: str) -> int:
    """ID: actual int, or string of digits (JSON keys arrive as strings)."""
    if isinstance(value, str) and value.strip().isdigit():
        digits = value.strip().lstrip("0") or "0"
        if len(digits) > 13:  # Exceeds MAX_INT boundary; also protects against int() limit
            raise ValidationError(f"השדה '{field}' גדול מדי")
        value = int(digits)
    return require_int(value, field, min_value=1)


# ---------------------------------------------------------------------------
# Receive, sale, count
# ---------------------------------------------------------------------------

def receive_po(store, po_id, receipts: dict | None = None) -> dict:
    """Receives goods for a purchase order in ``sent``/``partially_received`` status.

    ``receipts``: mapping of ``product_id -> qty`` currently received (digit-string
    keys are accepted for JSON convenience). ``None`` = all remaining unreceived balance.
    Receipt exceeding the balance, a product not in the order, non-positive quantity, or
    an order in an inappropriate status are rejected without any writes. Creates a ``purchase``
    movement for each item, updates ``qty_received`` and status (``received`` if completed,
    otherwise ``partially_received``), and sets ``received_at`` upon completion.
    Everything in a single transaction; returns the updated order (like ``get_po``).
    """
    po_id = _coerce_id(po_id, "po_id")
    # Locked from the start: reading the balance and validation must be inside
    # the write transaction, otherwise two concurrent receipts read the same balance.
    with store.transaction():
        return _receive_po_locked(store, po_id, receipts)


def _receive_po_locked(store, po_id: int, receipts: dict | None) -> dict:
    """``receive_po`` body — runs only inside a locked write transaction."""
    po = store.get_po(po_id)
    status = po.get("status")
    if status not in ("sent", "partially_received"):
        raise ConflictError(
            f"אפשר לקבל סחורה רק להזמנה שנשלחה או התקבלה חלקית "
            f"(הזמנה {po_id} במצב '{status}')"
        )

    items = {int(item["product_id"]): item for item in po.get("items", [])}
    remaining = {
        pid: int(item["qty_ordered"]) - int(item["qty_received"])
        for pid, item in items.items()
    }

    if receipts is None:
        plan = {pid: qty for pid, qty in remaining.items() if qty > 0}
        if not plan:
            raise ConflictError(f"להזמנה {po_id} לא נשארה יתרה לקבלה")
    else:
        if not isinstance(receipts, dict) or not receipts:
            raise ValidationError("receipts חייב להיות מיפוי לא ריק של product_id לכמות")
        plan = {}
        for raw_pid, raw_qty in receipts.items():
            pid = _coerce_id(raw_pid, "product_id")
            qty = require_int(raw_qty, "qty", min_value=1)
            if pid in plan:
                raise ValidationError(f"מוצר {pid} מופיע פעמיים בקבלה")
            if pid not in items:
                raise ValidationError(f"מוצר {pid} אינו חלק מהזמנה {po_id}")
            if qty > remaining[pid]:
                raise ValidationError(
                    f"אי אפשר לקבל {qty} יחידות ממוצר {pid}: "
                    f"נותרו לקבלה {remaining[pid]} בלבד"
                )
            plan[pid] = qty

    # Validation completed; from here on, a single atomic write.
    new_received = {
        pid: int(items[pid]["qty_received"]) + plan.get(pid, 0) for pid in items
    }
    fully = all(
        new_received[pid] >= int(items[pid]["qty_ordered"]) for pid in items
    )
    new_status = "received" if fully else "partially_received"
    now = _now_iso()

    conn = store.conn
    for pid in sorted(plan):
        conn.execute(
            "INSERT INTO stock_movements"
            " (product_id, kind, qty_delta, unit_cost_agorot, ref, note, created_at)"
            " VALUES (?, 'purchase', ?, ?, ?, ?, ?)",
            (
                pid,
                plan[pid],
                int(items[pid].get("unit_cost_agorot") or 0),
                f"PO-{po_id}",
                f"קבלת סחורה מהזמנת רכש {po_id}",
                now,
            ),
        )
        conn.execute(
            "UPDATE purchase_order_items SET qty_received = ?"
            " WHERE po_id = ? AND product_id = ?",
            (new_received[pid], po_id, pid),
        )
    if fully:
        conn.execute(
            "UPDATE purchase_orders SET status = ?, received_at = ? WHERE id = ?",
            (new_status, now, po_id),
        )
    else:
        conn.execute(
            "UPDATE purchase_orders SET status = ? WHERE id = ?",
            (new_status, po_id),
        )
    return store.get_po(po_id)


def record_sale(store, product_id, qty, ref: str = "") -> dict:
    """Records a sale: a negative ``sale`` movement at the current product cost.

    Quantity must be a positive integer. Insufficient stock is rejected by the Store
    (``InsufficientStockError``) without writing. Returns the movement.
    """
    product_id = _coerce_id(product_id, "product_id")
    qty = require_int(qty, "qty", min_value=1)
    with store.transaction():
        product = store.get_product(product_id)
        _require_active(product)
        return store.add_movement(
            product_id,
            "sale",
            -qty,
            unit_cost_agorot=int(product.get("cost_agorot") or 0),
            ref=ref or "",
            note="מכירה",
        )


def _require_active(product: dict) -> None:
    """Sale/adjustment on an inactive product are rejected — the product is discontinued from the catalog."""
    if not product.get("active", 1):
        raise ConflictError(
            f"מוצר '{product.get('sku')}' אינו פעיל — אי אפשר לרשום עליו מכירה או התאמת מלאי"
        )


def adjust_stock(store, product_id, new_on_hand, note: str = "") -> dict | None:
    """Adjusts inventory to actual count: a ``count`` movement for the difference only.

    Returns the movement, or ``None`` if the inventory already equals the target (no difference).
    """
    product_id = _coerce_id(product_id, "product_id")
    new_on_hand = require_int(new_on_hand, "new_on_hand", min_value=0)
    # Reading the balance and calculating the difference inside a locked write transaction, so
    # that two concurrent adjustments do not calculate the difference from the same old balance.
    with store.transaction():
        product = store.get_product(product_id)
        _require_active(product)
        diff = new_on_hand - int(store.on_hand(product_id))
        if diff == 0:
            return None
        return store.add_movement(
            product_id,
            "count",
            diff,
            unit_cost_agorot=int(product.get("cost_agorot") or 0),
            ref="",
            note=note or "התאמת מלאי לפי ספירה",
        )


# ---------------------------------------------------------------------------
# Inventory analysis
# ---------------------------------------------------------------------------

def low_stock(store) -> list[dict]:
    """Active products with ``on_hand <= reorder_point``, most severe first.

    Each row is the product row plus ``on_hand``, ``suggested_qty``
    (based on ``reorder_quantity``) and ``deficit`` (``on_hand - reorder_point``,
    more negative the more severe). Sorted by severity then SKU.
    """
    rows = []
    for product in store.list_products(active_only=True):
        on_hand = int(store.on_hand(product["id"]))
        reorder_point = int(product.get("reorder_point") or 0)
        if on_hand > reorder_point:
            continue
        row = dict(product)
        row["on_hand"] = on_hand
        row["deficit"] = on_hand - reorder_point
        row["suggested_qty"] = reorder_quantity(
            on_hand, reorder_point, int(product.get("reorder_qty") or 0)
        )
        rows.append(row)
    rows.sort(key=lambda r: (r["deficit"], str(r.get("sku", ""))))
    return rows


def reorder_plan(store) -> list[dict]:
    """Groups ``low_stock`` by supplier, with cost estimate in agorot.

    Each group: ``{supplier_id, supplier_name, lead_time_days, items,
    est_total_agorot}`` where the estimate is
    ``suggested_qty * cost_agorot`` per item. A product without a supplier is grouped under
    ``supplier_id=None``, name "No supplier" and ``lead_time_days=None``,
    and this group is always last. The rest of the groups are sorted by supplier name.
    """
    suppliers = {int(s["id"]): s for s in store.list_suppliers()}
    groups: dict = {}
    for item in low_stock(store):
        supplier_id = item.get("supplier_id")
        supplier_id = int(supplier_id) if supplier_id is not None else None
        if supplier_id is not None and supplier_id not in suppliers:
            supplier_id = None  # Deleted/unknown supplier — do not invent a name
        group = groups.get(supplier_id)
        if group is None:
            if supplier_id is None:
                group = {
                    "supplier_id": None,
                    "supplier_name": "ללא ספק",
                    "lead_time_days": None,
                    "items": [],
                    "est_total_agorot": 0,
                }
            else:
                supplier = suppliers[supplier_id]
                group = {
                    "supplier_id": supplier_id,
                    "supplier_name": supplier.get("name", ""),
                    "lead_time_days": supplier.get("lead_time_days"),
                    "items": [],
                    "est_total_agorot": 0,
                }
            groups[supplier_id] = group
        group["items"].append(item)
        group["est_total_agorot"] += int(item["suggested_qty"]) * int(
            item.get("cost_agorot") or 0
        )
    return sorted(
        groups.values(),
        key=lambda g: (g["supplier_id"] is None, str(g["supplier_name"])),
    )


def valuation(store) -> dict:
    """Inventory value of active products with positive stock, in agorot.

    ``{total_cost_agorot, total_retail_agorot, product_count, units,
    by_category}`` where ``by_category`` maps a category (as is, including
    empty string) to ``{units, cost_agorot, retail_agorot}``.
    ``product_count`` counts only products with actual stock.
    """
    total_cost = 0
    total_retail = 0
    product_count = 0
    units = 0
    by_category: dict[str, dict] = {}
    for product in store.list_products(active_only=True):
        on_hand = int(store.on_hand(product["id"]))
        if on_hand <= 0:
            continue
        cost = on_hand * int(product.get("cost_agorot") or 0)
        retail = on_hand * int(product.get("price_agorot") or 0)
        total_cost += cost
        total_retail += retail
        product_count += 1
        units += on_hand
        bucket = by_category.setdefault(
            product.get("category") or "",
            {"units": 0, "cost_agorot": 0, "retail_agorot": 0},
        )
        bucket["units"] += on_hand
        bucket["cost_agorot"] += cost
        bucket["retail_agorot"] += retail
    return {
        "total_cost_agorot": total_cost,
        "total_retail_agorot": total_retail,
        "product_count": product_count,
        "units": units,
        "by_category": by_category,
    }


def _parse_day(value, field: str = "today") -> datetime.date:
    """Accepts a ``date``/``datetime``/YYYY-MM-DD string and returns a ``date``."""
    if value is None:
        return datetime.date.today()
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(validate_date(value, field))


def dead_stock(store, days: int = 90, today=None) -> list[dict]:
    """Active products with stock, with no sales in the last ``days`` days.

    Includes products that were never sold. A sale exactly ``days`` days ago
    is still considered within the window (not dead). Each row is the product row plus
    ``on_hand``, ``last_sale_at`` (timestamp of the last movement or ``None``)
    and ``days_since_sale`` (``None`` if never). Sorted: never sold
    first, then the oldest sale, and then SKU.
    """
    days = require_int(days, "days", min_value=0)
    today_date = _parse_day(today)
    cutoff = today_date - datetime.timedelta(days=days)

    # Last sale per product — a single query instead of a limited list_movements.
    last_sale: dict[int, str] = {}
    conn = getattr(store, "conn", None)
    if conn is not None:
        for row in conn.execute(
            "SELECT product_id, MAX(created_at) AS last_at FROM stock_movements"
            " WHERE kind = 'sale' GROUP BY product_id"
        ):
            last_sale[int(row[0])] = row[1]
    else:  # Interface backup without conn (unexpected according to specification)
        for movement in store.list_movements(limit=100000):
            if movement.get("kind") != "sale":
                continue
            pid = int(movement["product_id"])
            created = str(movement.get("created_at") or "")
            if created > last_sale.get(pid, ""):
                last_sale[pid] = created

    rows = []
    for product in store.list_products(active_only=True):
        on_hand = int(store.on_hand(product["id"]))
        if on_hand <= 0:
            continue
        last_at = last_sale.get(int(product["id"]))
        last_day = None
        if last_at:
            try:
                last_day = datetime.date.fromisoformat(str(last_at)[:10])
            except ValueError:
                last_day = None
        if last_day is not None and last_day >= cutoff:
            continue
        row = dict(product)
        row["on_hand"] = on_hand
        row["last_sale_at"] = last_at
        row["days_since_sale"] = (
            (today_date - last_day).days if last_day is not None else None
        )
        rows.append(row)
    rows.sort(
        key=lambda r: (
            r["last_sale_at"] is not None,
            str(r["last_sale_at"] or ""),
            str(r.get("sku", "")),
        )
    )
    return rows


def po_totals(store) -> dict:
    """Count and sum (agorot) of purchase orders by status.

    Returns a mapping for each status from the spec (including zeros):
    ``{status: {"count": n, "total_agorot": sum}}``. The sum is the total
    order amount (``qty_ordered * unit_cost_agorot``), not just what was received.
    """
    totals = {
        status: {"count": 0, "total_agorot": 0} for status in PO_STATUSES
    }
    for po in store.list_pos():
        status = po.get("status")
        if status not in totals:
            totals[status] = {"count": 0, "total_agorot": 0}
        total = po.get("total_agorot")
        if total is None:  # list_pos does not have to include an amount; get_po does
            total = store.get_po(po["id"]).get("total_agorot", 0)
        totals[status]["count"] += 1
        totals[status]["total_agorot"] += int(total or 0)
    return totals


# ---------------------------------------------------------------------------
# Demo data
# ---------------------------------------------------------------------------

def seed_demo(store) -> dict:
    """Seeds demo data tagged with the Hebrew prefix meaning "Demo —": 2 suppliers, 6 products, 1 order.

    Idempotent: if there are already any products, it touches nothing and returns
    ``{"seeded": False, ...}`` with existing counts. A demo supplier that already exists
    with the same name (e.g., from an interrupted run) is recycled instead of duplicating.
    Some products are intentionally below the reorder point so low-stock screens
    and the ordering plan show content immediately. The order is created and sent (``sent``)
    so receiving can be practiced; it is not received automatically.
    """
    with store.transaction():
        return _seed_demo_locked(store)


def _seed_demo_locked(store) -> dict:
    """``seed_demo`` body — single transaction: failure halfway leaves no half-demo state."""
    existing_products = store.list_products()
    if existing_products:
        return {
            "seeded": False,
            "suppliers": len(store.list_suppliers()),
            "products": len(existing_products),
            "purchase_orders": len(store.list_pos()),
        }

    suppliers_by_name = {s.get("name"): s for s in store.list_suppliers()}

    def ensure_supplier(data: dict) -> dict:
        found = suppliers_by_name.get(data["name"])
        if found is not None:
            return found
        created = store.add_supplier(data)
        suppliers_by_name[created.get("name")] = created
        return created

    supplier_a = ensure_supplier(
        {
            "name": "דמו — ספק משקאות",
            "contact_name": "דמו — איש קשר",
            "email": "",
            "phone": "",
            "lead_time_days": 3,
            "notes": "דמו — ספק לדוגמה בלבד",
        }
    )
    supplier_b = ensure_supplier(
        {
            "name": "דמו — ספק חטיפים",
            "contact_name": "דמו — איש קשר",
            "email": "",
            "phone": "",
            "lead_time_days": 5,
            "notes": "דמו — ספק לדוגמה בלבד",
        }
    )

    # sku, name, category, supplier, cost, price, reorder_point, reorder_qty, opening, sold
    demo_products = [
        ("DEMO-001", "דמו — בקבוק מים 500 מ\"ל", "דמו — משקאות", supplier_a,
         120, 350, 24, 48, 60, 12),
        ("DEMO-002", "דמו — פחית קולה 330 מ\"ל", "דמו — משקאות", supplier_a,
         180, 500, 24, 48, 20, 8),   # Below reorder point
        ("DEMO-003", "דמו — מיץ תפוזים ליטר", "דמו — משקאות", supplier_a,
         450, 990, 12, 24, 30, 0),
        ("DEMO-004", "דמו — חטיף בוטנים 100 גרם", "דמו — חטיפים", supplier_b,
         250, 690, 20, 40, 15, 5),   # Below reorder point
        ("DEMO-005", "דמו — שוקולד מריר 100 גרם", "דמו — חטיפים", supplier_b,
         380, 890, 10, 20, 40, 0),
        ("DEMO-006", "דמו — מסטיק מנטה", "דמו — חטיפים", supplier_b,
         90, 290, 30, 60, 25, 0),    # Below reorder point
    ]
    product_ids: list[int] = []
    created_by_sku: dict[str, dict] = {}
    for (sku, name, category, supplier, cost, price,
         reorder_point, reorder_qty, opening, sold) in demo_products:
        product = store.add_product(
            {
                "sku": sku,
                "name": name,
                "category": category,
                "supplier_id": supplier["id"],
                "cost_agorot": cost,
                "price_agorot": price,
                "reorder_point": reorder_point,
                "reorder_qty": reorder_qty,
                "active": 1,
            }
        )
        product_ids.append(int(product["id"]))
        created_by_sku[sku] = product
        if opening:
            store.add_movement(
                product["id"], "purchase", opening,
                unit_cost_agorot=cost,
                ref="דמו — מלאי פתיחה",
                note="דמו — מלאי פתיחה לדוגמה",
            )
        if sold:
            store.add_movement(
                product["id"], "sale", -sold,
                unit_cost_agorot=cost,
                ref="דמו — מכירה לדוגמה",
                note="דמו — מכירה לדוגמה",
            )

    expected = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    po = store.create_po(
        supplier_a["id"],
        [
            {
                "product_id": created_by_sku["DEMO-002"]["id"],
                "qty_ordered": 48,
                "unit_cost_agorot": 180,
            },
            {
                "product_id": created_by_sku["DEMO-003"]["id"],
                "qty_ordered": 24,
                "unit_cost_agorot": 450,
            },
        ],
        expected_date=expected,
        note="דמו — הזמנת רכש לדוגמה",
    )
    store.set_po_status(po["id"], "sent")

    return {
        "seeded": True,
        "suppliers": 2,
        "products": len(product_ids),
        "purchase_orders": 1,
        "supplier_ids": [int(supplier_a["id"]), int(supplier_b["id"])],
        "product_ids": product_ids,
        "po_id": int(po["id"]),
    }
