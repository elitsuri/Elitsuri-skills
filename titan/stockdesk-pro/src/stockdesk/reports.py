"""Hebrew (RTL) Markdown reports for StockDesk Pro.

All reports are built from Store and services data only, without additional I/O.
User data (product/supplier/category names/notes) is always escaped:
``|`` becomes ``\\|`` so as not to break Markdown tables, and ``<``/``>``/``&``
become HTML entities so raw HTML is not generated, and ``[ ] ( ) !``
and backslash are escaped so a product name does not become a link/image
(``[text](address)`` / ``![alt](address)``) in the report.
"""

from __future__ import annotations

from typing import Any

from . import services
from .domain import format_ils

__all__ = ["dashboard_md", "low_stock_md", "valuation_md", "purchase_order_md"]

_STATUS_HE = {
    "draft": "טיוטה",
    "sent": "נשלחה",
    "partially_received": "התקבלה חלקית",
    "received": "התקבלה",
    "cancelled": "בוטלה",
}

_OPEN_STATUSES = ("draft", "sent", "partially_received")


def _esc(value: Any) -> str:
    """Escape for user data inside Markdown: no raw HTML, no table breakage."""
    if value is None:
        return ""
    text = str(value)
    # Order is important: & first to avoid duplicating entities created by subsequent replacements,
    # then < > for entities, and finally | and backslash for Markdown tables.
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    # Markdown links/images: [text](address) and ![alt](address).
    # The backslash was already doubled above, so the escape here will not be doubled again.
    for ch in "[]()!":
        text = text.replace(ch, "\\" + ch)
    # A newline inside a cell/line breaks the report structure — converted to a space.
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return text.strip()


def _num(value: Any, default: int = 0) -> int:
    """Returns a safe int from a value that might be missing/None."""
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _money(value: Any) -> str:
    return format_ils(_num(value))


def _status_he(status: Any) -> str:
    return _STATUS_HE.get(str(status), _esc(status))


def _supplier_name(store: Any, supplier_id: Any, cache: dict[Any, str]) -> str:
    if supplier_id is None:
        return "ללא ספק"
    if supplier_id not in cache:
        name = ""
        try:
            supplier = store.get_supplier(supplier_id)
        except Exception:
            supplier = None
        if isinstance(supplier, dict):
            name = str(supplier.get("name") or "")
        cache[supplier_id] = name
    return cache[supplier_id] or "ללא ספק"


def _product_label(store: Any, item: dict, cache: dict[Any, dict]) -> tuple[str, str]:
    """(sku, name) for an order item — from the item itself or from the product in the Store."""
    sku = str(item.get("sku") or "")
    name = str(item.get("name") or item.get("product_name") or "")
    product_id = item.get("product_id")
    if (not sku or not name) and product_id is not None:
        if product_id not in cache:
            try:
                product = store.get_product(product_id)
            except Exception:
                product = None
            cache[product_id] = product if isinstance(product, dict) else {}
        product = cache[product_id]
        sku = sku or str(product.get("sku") or "")
        name = name or str(product.get("name") or "")
    return sku, name


def _low_stock_table(store: Any, items: list[dict]) -> list[str]:
    if not items:
        return ["אין פריטים במלאי נמוך. 🎉", ""]
    cache: dict[Any, str] = {}
    lines = [
        "| מק\"ט | מוצר | ספק | במלאי | נקודת הזמנה | כמות מוצעת להזמנה |",
        "|---|---|---|---:|---:|---:|",
    ]
    for item in items:
        supplier = item.get("supplier_name") or _supplier_name(
            store, item.get("supplier_id"), cache
        )
        lines.append(
            "| {sku} | {name} | {supplier} | {on_hand} | {point} | {suggested} |".format(
                sku=_esc(item.get("sku")),
                name=_esc(item.get("name")),
                supplier=_esc(supplier),
                on_hand=_num(item.get("on_hand")),
                point=_num(item.get("reorder_point")),
                suggested=_num(item.get("suggested_qty")),
            )
        )
    lines.append("")
    return lines


def _reorder_plan_lines(plan: list[dict]) -> list[str]:
    if not plan:
        return ["אין צורך בהזמנות חדשות כרגע.", ""]
    lines: list[str] = []
    for group in plan:
        supplier = _esc(group.get("supplier_name") or "ללא ספק")
        lead = _num(group.get("lead_time_days"))
        lines.append(f"### ספק: {supplier} (זמן אספקה: {lead} ימים)")
        lines.append("")
        lines.append("| מק\"ט | מוצר | במלאי | כמות מוצעת | עלות משוערת |")
        lines.append("|---|---|---:|---:|---:|")
        for item in group.get("items") or []:
            qty = _num(item.get("suggested_qty"))
            est = item.get("est_total_agorot")
            if est is None:
                est = qty * _num(item.get("cost_agorot"))
            lines.append(
                "| {sku} | {name} | {on_hand} | {qty} | {est} |".format(
                    sku=_esc(item.get("sku")),
                    name=_esc(item.get("name")),
                    on_hand=_num(item.get("on_hand")),
                    qty=qty,
                    est=_money(est),
                )
            )
        lines.append("")
        lines.append(f"**סה\"כ משוער לספק: {_money(group.get('est_total_agorot'))}**")
        lines.append("")
    return lines


def _valuation_lines(valuation: dict) -> list[str]:
    lines = [
        f"- שווי מלאי בעלות: **{_money(valuation.get('total_cost_agorot'))}**",
        f"- שווי מלאי במחיר מכירה: **{_money(valuation.get('total_retail_agorot'))}**",
        f"- מוצרים פעילים עם מלאי: {_num(valuation.get('product_count'))}",
        f"- סך יחידות במלאי: {_num(valuation.get('units'))}",
        "",
    ]
    by_category = valuation.get("by_category") or {}
    if isinstance(by_category, dict) and by_category:
        lines.append("| קטגוריה | יחידות | שווי בעלות | שווי במחיר מכירה |")
        lines.append("|---|---:|---:|---:|")
        for category in sorted(by_category, key=lambda c: str(c)):
            data = by_category.get(category) or {}
            label = _esc(category) if str(category).strip() else "ללא קטגוריה"
            lines.append(
                "| {cat} | {units} | {cost} | {retail} |".format(
                    cat=label,
                    units=_num(data.get("units")),
                    cost=_money(data.get("cost_agorot")),
                    retail=_money(data.get("retail_agorot")),
                )
            )
        lines.append("")
    return lines


def _po_totals_map(store: Any) -> dict[str, dict[str, int]]:
    """Normalizes po_totals to the format {status: {count, total_agorot}}."""
    try:
        raw = services.po_totals(store)
    except Exception:
        raw = {}
    if isinstance(raw, dict) and isinstance(raw.get("by_status"), dict):
        raw = raw["by_status"]
    result: dict[str, dict[str, int]] = {}
    if isinstance(raw, dict):
        for status, data in raw.items():
            if isinstance(data, dict):
                result[str(status)] = {
                    "count": _num(data.get("count")),
                    "total_agorot": _num(
                        data.get("total_agorot", data.get("sum_agorot"))
                    ),
                }
            elif isinstance(data, (tuple, list)) and data:
                result[str(status)] = {
                    "count": _num(data[0]),
                    "total_agorot": _num(data[1]) if len(data) > 1 else 0,
                }
            else:
                result[str(status)] = {"count": _num(data), "total_agorot": 0}
    return result


def _open_pos_lines(store: Any) -> list[str]:
    try:
        pos = store.list_pos()
    except Exception:
        pos = []
    open_pos = [p for p in (pos or []) if str(p.get("status")) in _OPEN_STATUSES]
    if not open_pos:
        return ["אין הזמנות רכש פתוחות.", ""]
    cache: dict[Any, str] = {}
    lines = [
        "| הזמנה | ספק | סטטוס | תאריך צפוי | סכום |",
        "|---:|---|---|---|---:|",
    ]
    for po in open_pos:
        total = po.get("total_agorot")
        if total is None:
            try:
                total = store.get_po(po.get("id")).get("total_agorot")
            except Exception:
                total = None
        supplier = po.get("supplier_name") or _supplier_name(
            store, po.get("supplier_id"), cache
        )
        lines.append(
            "| {id} | {supplier} | {status} | {expected} | {total} |".format(
                id=_num(po.get("id")),
                supplier=_esc(supplier),
                status=_status_he(po.get("status")),
                expected=_esc(po.get("expected_date") or "—"),
                total=_money(total) if total is not None else "—",
            )
        )
    lines.append("")
    return lines


def _wrap(title: str, body_lines: list[str]) -> str:
    lines = ['<div dir="rtl" lang="he">', "", f"# {title}", ""]
    lines.extend(body_lines)
    lines.append("</div>")
    lines.append("")
    return "\n".join(lines)


def dashboard_md(store: Any) -> str:
    """Full dashboard: metrics, low stock, order plan, inventory value, open orders."""
    valuation = services.valuation(store)
    low = services.low_stock(store)
    plan = services.reorder_plan(store)
    totals = _po_totals_map(store)
    open_count = sum(
        totals.get(status, {}).get("count", 0) for status in _OPEN_STATUSES
    )

    body: list[str] = ["## מדדים", ""]
    body.append(f"- מוצרים פעילים עם מלאי: {_num(valuation.get('product_count'))}")
    body.append(f"- סך יחידות במלאי: {_num(valuation.get('units'))}")
    body.append(f"- שווי מלאי בעלות: **{_money(valuation.get('total_cost_agorot'))}**")
    body.append(
        f"- שווי מלאי במחיר מכירה: **{_money(valuation.get('total_retail_agorot'))}**"
    )
    body.append(f"- פריטים במלאי נמוך: {len(low)}")
    body.append(f"- הזמנות רכש פתוחות: {open_count}")
    body.append("")

    body.append("## מלאי נמוך")
    body.append("")
    body.extend(_low_stock_table(store, low))

    body.append("## תוכנית הזמנה מחדש")
    body.append("")
    body.extend(_reorder_plan_lines(plan))

    body.append("## שווי מלאי")
    body.append("")
    body.extend(_valuation_lines(valuation))

    body.append("## הזמנות רכש פתוחות")
    body.append("")
    body.extend(_open_pos_lines(store))

    if totals:
        body.append("## הזמנות רכש לפי סטטוס")
        body.append("")
        body.append("| סטטוס | כמות | סכום |")
        body.append("|---|---:|---:|")
        for status in ("draft", "sent", "partially_received", "received", "cancelled"):
            if status in totals:
                data = totals[status]
                body.append(
                    f"| {_status_he(status)} | {data['count']} | "
                    f"{_money(data['total_agorot'])} |"
                )
        body.append("")

    return _wrap("StockDesk Pro — לוח בקרה", body)


def low_stock_md(store: Any) -> str:
    """Low stock report only, including suggested order quantity for each item."""
    low = services.low_stock(store)
    body = ["## פריטים שדורשים הזמנה", ""]
    body.extend(_low_stock_table(store, low))
    return _wrap("StockDesk Pro — מלאי נמוך", body)


def valuation_md(store: Any) -> str:
    """Inventory value report: total amounts and breakdown by category."""
    valuation = services.valuation(store)
    body = ["## שווי מלאי", ""]
    body.extend(_valuation_lines(valuation))
    return _wrap("StockDesk Pro — שווי מלאי", body)


def purchase_order_md(store: Any, po_id: int) -> str:
    """Purchase order document ready for printing or manual sending to the supplier."""
    po = store.get_po(po_id)
    cache: dict[Any, str] = {}
    supplier_name = po.get("supplier_name") or _supplier_name(
        store, po.get("supplier_id"), cache
    )

    body: list[str] = [
        f"- מספר הזמנה: {_num(po.get('id'))}",
        f"- ספק: {_esc(supplier_name)}",
        f"- סטטוס: {_status_he(po.get('status'))}",
    ]
    # Supplier contact details, if present — also user data and therefore escaped.
    try:
        supplier = store.get_supplier(po.get("supplier_id"))
    except Exception:
        supplier = None
    if isinstance(supplier, dict):
        if supplier.get("contact_name"):
            body.append(f"- איש קשר: {_esc(supplier.get('contact_name'))}")
        if supplier.get("email"):
            body.append(f"- דוא\"ל: {_esc(supplier.get('email'))}")
        if supplier.get("phone"):
            body.append(f"- טלפון: {_esc(supplier.get('phone'))}")
    if po.get("expected_date"):
        body.append(f"- תאריך אספקה צפוי: {_esc(po.get('expected_date'))}")
    if po.get("created_at"):
        body.append(f"- נוצרה בתאריך: {_esc(po.get('created_at'))}")
    if po.get("note"):
        body.append(f"- הערה: {_esc(po.get('note'))}")
    body.append("")

    items = po.get("items") or []
    product_cache: dict[Any, dict] = {}
    computed_total = 0
    body.append("| מק\"ט | מוצר | כמות שהוזמנה | כמות שהתקבלה | יתרה | מחיר יחידה | סכום שורה |")
    body.append("|---|---|---:|---:|---:|---:|---:|")
    for item in items:
        sku, name = _product_label(store, item, product_cache)
        ordered = _num(item.get("qty_ordered"))
        received = _num(item.get("qty_received"))
        unit_cost = _num(item.get("unit_cost_agorot"))
        line_total = ordered * unit_cost
        computed_total += line_total
        body.append(
            "| {sku} | {name} | {ordered} | {received} | {remaining} | "
            "{unit} | {line} |".format(
                sku=_esc(sku),
                name=_esc(name),
                ordered=ordered,
                received=received,
                remaining=max(ordered - received, 0),
                unit=_money(unit_cost),
                line=_money(line_total),
            )
        )
    body.append("")
    total = po.get("total_agorot")
    if total is None:
        total = computed_total
    body.append(f"**סה\"כ להזמנה: {_money(total)}**")
    body.append("")

    return _wrap(f"הזמנת רכש #{_num(po.get('id'))}", body)
