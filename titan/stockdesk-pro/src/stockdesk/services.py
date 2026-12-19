"""לוגיקה עסקית של StockDesk Pro מעל ``Store``.

כל הפונקציות מקבלות ``store`` כפרמטר ראשון ועובדות מול הממשק שבמפרט
(``docs/SPEC.md``). כסף תמיד מספר שלם באגורות, כמויות מספרים שלמים,
הודעות שגיאה בעברית. אין כאן רשת, אין שליחת הודעות ואין פרטים אישיים —
נתוני הדמו מסומנים "דמו —" בלבד.

הערת מימוש על ``receive_po``/``adjust_stock``: כל הקריאה, הוולידציה
והכתיבה רצות בתוך ``store.transaction()`` אחד מההתחלה
(``BEGIN IMMEDIATE``), כך ששתי קבלות מקבילות של אותה הזמנה (גם
מחיבורים/תהליכים שונים לאותו קובץ) מסתדרות בתור: השנייה רואה את
היתרה המעודכנת ונדחית במקום להכפיל מלאי. אין בממשק ה־Store מתודה
לעדכון ``qty_received``/``received_at``, ולכן הקבלה כותבת ישירות
דרך ``store.conn`` בתוך אותה טרנזקציה נעולה.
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
    """חותמת זמן ISO UTC בשניות, כמו ``created_at`` במפרט ה־Store."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _coerce_id(value: object, field: str) -> int:
    """מזהה: int ממש, או מחרוזת ספרות (מפתחות JSON מגיעים כמחרוזות)."""
    if isinstance(value, str) and value.strip().isdigit():
        digits = value.strip().lstrip("0") or "0"
        if len(digits) > 13:  # מעבר לגבול MAX_INT; גם מגן ממגבלת int()
            raise ValidationError(f"השדה '{field}' גדול מדי")
        value = int(digits)
    return require_int(value, field, min_value=1)


# ---------------------------------------------------------------------------
# קבלה, מכירה, ספירה
# ---------------------------------------------------------------------------

def receive_po(store, po_id, receipts: dict | None = None) -> dict:
    """מקבל סחורה להזמנת רכש במצב ``sent``/``partially_received``.

    ``receipts``: מיפוי ``product_id -> qty`` שהתקבל כעת (מפתחות
    מחרוזת־ספרות מתקבלים, לנוחות JSON). ``None`` = כל היתרה שטרם
    התקבלה. קבלה מעל היתרה, מוצר שאינו בהזמנה, כמות לא חיובית או
    הזמנה במצב לא מתאים נדחים בלי שום כתיבה. יוצר תנועת ``purchase``
    לכל פריט, מעדכן ``qty_received`` וסטטוס (``received`` אם הושלם,
    אחרת ``partially_received``), וקובע ``received_at`` בסגירה.
    הכל ב־transaction אחד; מחזיר את ההזמנה המעודכנת (כמו ``get_po``).
    """
    po_id = _coerce_id(po_id, "po_id")
    # נעילה מההתחלה: קריאת היתרה והוולידציה חייבות להיות בתוך
    # טרנזקציית הכתיבה, אחרת שתי קבלות מקבילות קוראות אותה יתרה.
    with store.transaction():
        return _receive_po_locked(store, po_id, receipts)


def _receive_po_locked(store, po_id: int, receipts: dict | None) -> dict:
    """גוף ``receive_po`` — רץ רק בתוך טרנזקציית כתיבה נעולה."""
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

    # ולידציה הסתיימה; מכאן כתיבה אחת אטומית.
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
    """רושם מכירה: תנועת ``sale`` שלילית בעלות המוצר הנוכחית.

    כמות חייבת להיות מספר שלם חיובי. מלאי חסר נדחה ב־Store
    (``InsufficientStockError``) בלי כתיבה. מחזיר את התנועה.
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
    """מכירה/התאמה על מוצר לא־פעיל נדחות — המוצר יצא מהקטלוג."""
    if not product.get("active", 1):
        raise ConflictError(
            f"מוצר '{product.get('sku')}' אינו פעיל — אי אפשר לרשום עליו מכירה או התאמת מלאי"
        )


def adjust_stock(store, product_id, new_on_hand, note: str = "") -> dict | None:
    """מתאים מלאי לספירה בפועל: תנועת ``count`` על ההפרש בלבד.

    מחזיר את התנועה, או ``None`` אם המלאי כבר שווה ליעד (אין הפרש).
    """
    product_id = _coerce_id(product_id, "product_id")
    new_on_hand = require_int(new_on_hand, "new_on_hand", min_value=0)
    # קריאת היתרה וחישוב ההפרש בתוך טרנזקציית כתיבה נעולה, כדי
    # ששתי התאמות מקבילות לא יחשבו הפרש מאותה יתרה ישנה.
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
# ניתוח מלאי
# ---------------------------------------------------------------------------

def low_stock(store) -> list[dict]:
    """מוצרים פעילים עם ``on_hand <= reorder_point``, חמורים קודם.

    כל שורה היא שורת המוצר בתוספת ``on_hand``, ``suggested_qty``
    (לפי ``reorder_quantity``) ו־``deficit`` (``on_hand - reorder_point``,
    שלילי ככל שחמור יותר). ממוין לפי חומרה ואז מק"ט.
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
    """מקבץ ``low_stock`` לפי ספק, עם אומדן עלות באגורות.

    כל קבוצה: ``{supplier_id, supplier_name, lead_time_days, items,
    est_total_agorot}`` כאשר האומדן הוא
    ``suggested_qty * cost_agorot`` לכל פריט. מוצר בלי ספק מקובץ תחת
    ``supplier_id=None``, שם "ללא ספק" ו־``lead_time_days=None``,
    והקבוצה הזו תמיד אחרונה. שאר הקבוצות ממוינות לפי שם ספק.
    """
    suppliers = {int(s["id"]): s for s in store.list_suppliers()}
    groups: dict = {}
    for item in low_stock(store):
        supplier_id = item.get("supplier_id")
        supplier_id = int(supplier_id) if supplier_id is not None else None
        if supplier_id is not None and supplier_id not in suppliers:
            supplier_id = None  # ספק שנמחק/לא מוכר — לא ממציאים שם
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
    """שווי מלאי של מוצרים פעילים עם מלאי חיובי, באגורות.

    ``{total_cost_agorot, total_retail_agorot, product_count, units,
    by_category}`` כאשר ``by_category`` ממפה קטגוריה (כפי שהיא, כולל
    מחרוזת ריקה) ל־``{units, cost_agorot, retail_agorot}``.
    ``product_count`` סופר רק מוצרים עם מלאי בפועל.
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
    """מקבל ``date``/``datetime``/מחרוזת YYYY-MM-DD ומחזיר ``date``."""
    if value is None:
        return datetime.date.today()
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(validate_date(value, field))


def dead_stock(store, days: int = 90, today=None) -> list[dict]:
    """מוצרים פעילים עם מלאי, בלי מכירה ב־``days`` הימים האחרונים.

    כולל מוצרים שמעולם לא נמכרו. מכירה בדיוק לפני ``days`` ימים
    נחשבת עדיין בתוך החלון (לא מת). כל שורה היא שורת המוצר בתוספת
    ``on_hand``, ``last_sale_at`` (חותמת התנועה האחרונה או ``None``)
    ו־``days_since_sale`` (``None`` אם מעולם). ממוין: מעולם לא נמכרו
    קודם, אחר כך המכירה הישנה ביותר, ואז מק"ט.
    """
    days = require_int(days, "days", min_value=0)
    today_date = _parse_day(today)
    cutoff = today_date - datetime.timedelta(days=days)

    # מכירה אחרונה לכל מוצר — שאילתה אחת במקום list_movements מוגבל.
    last_sale: dict[int, str] = {}
    conn = getattr(store, "conn", None)
    if conn is not None:
        for row in conn.execute(
            "SELECT product_id, MAX(created_at) AS last_at FROM stock_movements"
            " WHERE kind = 'sale' GROUP BY product_id"
        ):
            last_sale[int(row[0])] = row[1]
    else:  # גיבוי לממשק בלי conn (לא צפוי לפי המפרט)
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
    """ספירה וסכום (אגורות) של הזמנות רכש לפי סטטוס.

    מחזיר מיפוי לכל סטטוס מהמפרט (גם אפסים):
    ``{status: {"count": n, "total_agorot": sum}}``. הסכום הוא סך
    ההזמנה (``qty_ordered * unit_cost_agorot``), לא רק מה שהתקבל.
    """
    totals = {
        status: {"count": 0, "total_agorot": 0} for status in PO_STATUSES
    }
    for po in store.list_pos():
        status = po.get("status")
        if status not in totals:
            totals[status] = {"count": 0, "total_agorot": 0}
        total = po.get("total_agorot")
        if total is None:  # list_pos לא חייב לכלול סכום; get_po כן
            total = store.get_po(po["id"]).get("total_agorot", 0)
        totals[status]["count"] += 1
        totals[status]["total_agorot"] += int(total or 0)
    return totals


# ---------------------------------------------------------------------------
# נתוני דמו
# ---------------------------------------------------------------------------

def seed_demo(store) -> dict:
    """זורע נתוני דמו מסומנים "דמו —": 2 ספקים, 6 מוצרים, הזמנה אחת.

    אידמפוטנטי: אם כבר יש מוצרים (כלשהם) לא נוגע בכלום ומחזיר
    ``{"seeded": False, ...}`` עם הספירות הקיימות. ספק דמו שכבר קיים
    בשם זהה (למשל מריצה שנקטעה) ממוחזר במקום ליצור כפילות.
    חלק מהמוצרים מתחת לנקודת ההזמנה בכוונה, כדי שמסכי המלאי הנמוך
    ותוכנית ההזמנה יראו תוכן מיד. ההזמנה נוצרת ונשלחת (``sent``)
    כדי שאפשר יהיה לתרגל קבלה; היא לא מתקבלת אוטומטית.
    """
    with store.transaction():
        return _seed_demo_locked(store)


def _seed_demo_locked(store) -> dict:
    """גוף ``seed_demo`` — טרנזקציה אחת: כשל באמצע לא משאיר חצי דמו."""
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
         180, 500, 24, 48, 20, 8),   # מתחת לנקודת ההזמנה
        ("DEMO-003", "דמו — מיץ תפוזים ליטר", "דמו — משקאות", supplier_a,
         450, 990, 12, 24, 30, 0),
        ("DEMO-004", "דמו — חטיף בוטנים 100 גרם", "דמו — חטיפים", supplier_b,
         250, 690, 20, 40, 15, 5),   # מתחת לנקודת ההזמנה
        ("DEMO-005", "דמו — שוקולד מריר 100 גרם", "דמו — חטיפים", supplier_b,
         380, 890, 10, 20, 40, 0),
        ("DEMO-006", "דמו — מסטיק מנטה", "דמו — חטיפים", supplier_b,
         90, 290, 30, 60, 25, 0),    # מתחת לנקודת ההזמנה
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
