"""Owner reports for BakeryDesk Pro (read-only, exact integer math)."""

from __future__ import annotations

from datetime import date, timedelta

from .domain import (
    aging_bucket,
    format_milli,
    parse_date,
    round_half_up_div,
    validate_int,
    waste_percent_x100,
)
from .errors import ValidationError


def dashboard(service, on_date=None) -> dict:
    """One-screen summary for a day (default today)."""
    day = parse_date(on_date) if on_date else date.today()
    day_iso = day.isoformat()
    products = service.list_products(active_only=True)
    ingredients = service.list_ingredients(active_only=True)
    production = service.list_production_orders()
    todays_production = [p for p in production
                         if p["start_at"][:10] == day_iso]
    sales = [s for s in service.list_sales(status="completed")
             if s["sold_on"] == day_iso]
    invoices = service.list_invoices(status="open")
    cake_orders = service.list_cake_orders()
    upcoming_cakes = [o for o in cake_orders
                      if o["status"] in ("confirmed", "in_production",
                                         "ready")
                      and o["pickup_at"][:10] >= day_iso]
    arrears = arrears_aging(service, on_date=day)
    return {
        "date": day_iso,
        "business_name": service.get_setting("business_name", ""),
        "active_products": len(products),
        "active_ingredients": len(ingredients),
        "low_stock_ingredients": sum(
            1 for i in ingredients if i["is_low_stock"]),
        "expiring_ingredients_7d": len(service.expiry_alerts(7, day)),
        "finished_stock_qty": sum(p["finished_stock_qty"]
                                  for p in products),
        "production_today": len(todays_production),
        "production_planned": sum(1 for p in production
                                  if p["status"] == "planned"),
        "production_in_production": sum(
            1 for p in production if p["status"] == "in_production"),
        "sales_today_count": len(sales),
        "sales_today_gross_cents": sum(s["gross_cents"] for s in sales),
        "sales_today_net_cents": sum(s["net_cents"] for s in sales),
        "sales_today_vat_cents": sum(s["vat_cents"] for s in sales),
        "open_invoices": len(invoices),
        "open_invoice_balance_cents": sum(i["balance_cents"]
                                          for i in invoices),
        "upcoming_cake_orders": len(upcoming_cakes),
        "arrears_total_cents": arrears["total_cents"],
        "ingredient_stock_value_cents": sum(
            i["stock_value_cents"] for i in ingredients),
    }


def daily_production_sheet(service, on_date=None) -> dict:
    """The bake sheet for one day: orders, requirements, staffing."""
    day = parse_date(on_date) if on_date else date.today()
    day_iso = day.isoformat()
    orders = [p for p in service.list_production_orders()
              if p["start_at"][:10] == day_iso
              and p["status"] != "cancelled"]
    orders.sort(key=lambda p: (p["start_at"], p["id"]))
    requirements: dict[int, dict] = {}
    for order in orders:
        if order["status"] != "planned":
            continue
        for line in service.production_requirements(
                order["product_id"], order["batches"]):
            entry = requirements.setdefault(line["ingredient_id"], {
                "ingredient_id": line["ingredient_id"],
                "ingredient_name": line["ingredient_name"],
                "unit": line["unit"], "required_milli": 0,
                "stock_milli": line["stock_milli"],
            })
            entry["required_milli"] += line["required_milli"]
    requirement_rows = []
    for entry in requirements.values():
        entry["required"] = format_milli(entry["required_milli"])
        entry["stock"] = format_milli(entry["stock_milli"])
        entry["shortfall_milli"] = max(
            0, entry["required_milli"] - entry["stock_milli"])
        entry["shortfall"] = format_milli(entry["shortfall_milli"])
        requirement_rows.append(entry)
    requirement_rows.sort(key=lambda r: r["ingredient_name"])
    shifts = [s for s in service.list_shifts()
              if s["start_at"][:10] == day_iso
              and s["status"] != "cancelled"]
    cakes = [o for o in service.list_cake_orders()
             if o["pickup_at"][:10] == day_iso
             and o["status"] in ("confirmed", "in_production", "ready")]
    return {
        "date": day_iso,
        "production_orders": orders,
        "total_qty_planned": sum(o["qty_planned"] for o in orders),
        "ingredient_requirements": requirement_rows,
        "shifts": shifts,
        "cake_pickups": cakes,
    }


def waste_report(service, date_from=None, date_to=None) -> dict:
    """Waste by product/kind with waste % of produced quantity."""
    rows = service.list_waste(date_from=date_from, date_to=date_to)
    produced: dict[int, int] = {}
    for order in service.list_production_orders(status="done"):
        if date_from and (order["completed_at"] or "")[:10] < \
                parse_date(date_from).isoformat():
            continue
        if date_to and (order["completed_at"] or "")[:10] > \
                parse_date(date_to).isoformat():
            continue
        produced[order["product_id"]] = (
            produced.get(order["product_id"], 0)
            + (order["produced_qty"] or 0))
    by_product: dict[int, dict] = {}
    by_kind: dict[str, dict] = {}
    for row in rows:
        entry = by_product.setdefault(row["product_id"], {
            "product_id": row["product_id"],
            "product_name": row["product_name"],
            "wasted_qty": 0, "waste_cost_cents": 0,
        })
        entry["wasted_qty"] += row["qty"]
        entry["waste_cost_cents"] += row["cost_cents"]
        kind_entry = by_kind.setdefault(row["kind"], {
            "kind": row["kind"], "wasted_qty": 0, "waste_cost_cents": 0})
        kind_entry["wasted_qty"] += row["qty"]
        kind_entry["waste_cost_cents"] += row["cost_cents"]
    product_rows = []
    for product_id, entry in by_product.items():
        entry["produced_qty"] = produced.get(product_id, 0)
        entry["waste_percent_x100"] = waste_percent_x100(
            entry["wasted_qty"], entry["produced_qty"])
        product_rows.append(entry)
    product_rows.sort(key=lambda r: -r["waste_cost_cents"])
    total_produced = sum(produced.values())
    total_wasted = sum(r["qty"] for r in rows)
    return {
        "date_from": parse_date(date_from).isoformat() if date_from else None,
        "date_to": parse_date(date_to).isoformat() if date_to else None,
        "total_wasted_qty": total_wasted,
        "total_waste_cost_cents": sum(r["cost_cents"] for r in rows),
        "total_produced_qty": total_produced,
        "waste_percent_x100": waste_percent_x100(total_wasted,
                                                 total_produced),
        "by_product": product_rows,
        "by_kind": sorted(by_kind.values(),
                          key=lambda r: -r["waste_cost_cents"]),
        "records": rows,
    }


def best_sellers(service, date_from=None, date_to=None, limit=20) -> list[dict]:
    """Products ranked by quantity sold (sales + wholesale invoices)."""
    if not isinstance(limit, int) or isinstance(limit, bool) \
            or not 1 <= limit <= 1000:
        raise ValidationError("limit must be an integer between 1 and 1000.")
    start = parse_date(date_from).isoformat() if date_from else None
    end = parse_date(date_to).isoformat() if date_to else None
    totals: dict[int, dict] = {}

    def add(product_id, product_name, qty, gross):
        entry = totals.setdefault(product_id, {
            "product_id": product_id, "product_name": product_name,
            "qty_sold": 0, "gross_cents": 0})
        entry["qty_sold"] += qty
        entry["gross_cents"] += gross

    for sale in service.list_sales(status="completed"):
        if start and sale["sold_on"] < start:
            continue
        if end and sale["sold_on"] > end:
            continue
        for line in sale["lines"]:
            add(line["product_id"], line["product_name"], line["qty"],
                line["line_gross_cents"])
    for invoice in service.list_invoices():
        if invoice["status"] == "void":
            continue
        if start and invoice["issued_on"] < start:
            continue
        if end and invoice["issued_on"] > end:
            continue
        for line in invoice["lines"]:
            add(line["product_id"], line["product_name"], line["qty"],
                line["line_gross_cents"])
    for entry in totals.values():
        product = service.get_product(entry["product_id"])
        entry["unit_cost_cents"] = product["unit_cost_cents"]
        entry["estimated_food_cost_cents"] = (
            product["unit_cost_cents"] * entry["qty_sold"])
    result = sorted(totals.values(),
                    key=lambda r: (-r["qty_sold"], -r["gross_cents"],
                                   r["product_name"]))
    return result[:limit]


def revenue_vat_split(service, date_from=None, date_to=None) -> dict:
    """Revenue and exact VAT split across sales, invoices, cake orders.

    Sales and invoices count on their sale/issue date; cake orders
    count on their pickup date once confirmed or beyond (inquiries
    and cancelled orders never count as revenue). Net + VAT always
    equals gross because each document was split exactly at creation.
    """
    start = parse_date(date_from).isoformat() if date_from else None
    end = parse_date(date_to).isoformat() if date_to else None

    def in_range(day_iso):
        return (not start or day_iso >= start) and \
            (not end or day_iso <= end)

    buckets = {
        "sales": {"count": 0, "net_cents": 0, "vat_cents": 0,
                  "gross_cents": 0},
        "invoices": {"count": 0, "net_cents": 0, "vat_cents": 0,
                     "gross_cents": 0},
        "cake_orders": {"count": 0, "net_cents": 0, "vat_cents": 0,
                        "gross_cents": 0},
    }
    for sale in service.list_sales(status="completed"):
        if in_range(sale["sold_on"]):
            bucket = buckets["sales"]
            bucket["count"] += 1
            for key in ("net_cents", "vat_cents", "gross_cents"):
                bucket[key] += sale[key]
    for invoice in service.list_invoices():
        if invoice["status"] != "void" and in_range(invoice["issued_on"]):
            bucket = buckets["invoices"]
            bucket["count"] += 1
            for key in ("net_cents", "vat_cents", "gross_cents"):
                bucket[key] += invoice[key]
    for order in service.list_cake_orders():
        if order["status"] in ("confirmed", "in_production", "ready",
                               "delivered") \
                and in_range(order["pickup_at"][:10]):
            bucket = buckets["cake_orders"]
            bucket["count"] += 1
            for key in ("net_cents", "vat_cents", "gross_cents"):
                bucket[key] += order[key]
    total = {"count": sum(b["count"] for b in buckets.values()),
             "net_cents": sum(b["net_cents"] for b in buckets.values()),
             "vat_cents": sum(b["vat_cents"] for b in buckets.values()),
             "gross_cents": sum(b["gross_cents"]
                                for b in buckets.values())}
    return {"date_from": start, "date_to": end, **buckets, "total": total}


def revenue_by_month(service) -> list[dict]:
    """Monthly gross/net/VAT from sales, invoices and cake orders.

    Cake orders count on their pickup month once confirmed or
    beyond, exactly as in :func:`revenue_vat_split`.
    """
    months: dict[str, dict] = {}

    def add(day_iso, net, vat, gross):
        month = day_iso[:7]
        entry = months.setdefault(month, {
            "month": month, "documents": 0, "net_cents": 0,
            "vat_cents": 0, "gross_cents": 0})
        entry["documents"] += 1
        entry["net_cents"] += net
        entry["vat_cents"] += vat
        entry["gross_cents"] += gross

    for sale in service.list_sales(status="completed"):
        add(sale["sold_on"], sale["net_cents"], sale["vat_cents"],
            sale["gross_cents"])
    for invoice in service.list_invoices():
        if invoice["status"] != "void":
            add(invoice["issued_on"], invoice["net_cents"],
                invoice["vat_cents"], invoice["gross_cents"])
    for order in service.list_cake_orders():
        if order["status"] in ("confirmed", "in_production", "ready",
                               "delivered"):
            add(order["pickup_at"][:10], order["net_cents"],
                order["vat_cents"], order["gross_cents"])
    return [months[key] for key in sorted(months)]


def _arrears_rows(service, on_date) -> list[dict]:
    rows = []
    for sale in service.list_sales(status="completed"):
        if sale["balance_cents"] > 0:
            due = parse_date(sale["sold_on"])
            rows.append({
                "kind": "sale", "id": sale["id"],
                "customer_id": sale["customer_id"],
                "customer_name": sale["customer_name"],
                "due_on": sale["sold_on"],
                "balance_cents": sale["balance_cents"],
                "days_overdue": (on_date - due).days,
            })
    for invoice in service.list_invoices(status="open"):
        if invoice["balance_cents"] > 0:
            due = parse_date(invoice["due_on"])
            rows.append({
                "kind": "invoice", "id": invoice["id"],
                "customer_id": invoice["customer_id"],
                "customer_name": invoice["customer_name"],
                "due_on": invoice["due_on"],
                "balance_cents": invoice["balance_cents"],
                "days_overdue": (on_date - due).days,
            })
    for order in service.list_cake_orders():
        if order["balance_cents"] <= 0:
            continue
        if order["status"] in ("confirmed", "in_production", "ready",
                               "delivered"):
            due = parse_date(order["pickup_at"][:10])
        elif order["status"] == "cancelled":
            # An unpaid cancellation fee is arrears from the
            # cancellation date.
            due = parse_date((order["cancelled_at"] or "")[:10])
        else:
            continue
        if due <= on_date:
            rows.append({
                "kind": "cake_order", "id": order["id"],
                "customer_id": order["customer_id"],
                "customer_name": order["customer_name"],
                "due_on": due.isoformat(),
                "balance_cents": order["balance_cents"],
                "days_overdue": (on_date - due).days,
            })
    for row in rows:
        row["bucket"] = aging_bucket(row["days_overdue"])
    rows.sort(key=lambda r: (-r["days_overdue"], -r["balance_cents"]))
    return rows


def arrears(service, on_date=None) -> list[dict]:
    """Every unpaid balance that is due, oldest first."""
    day = parse_date(on_date) if on_date else date.today()
    return _arrears_rows(service, day)


def arrears_aging(service, on_date=None) -> dict:
    """Arrears grouped into aging buckets with honest totals."""
    day = parse_date(on_date) if on_date else date.today()
    rows = _arrears_rows(service, day)
    buckets = {name: {"bucket": name, "count": 0, "balance_cents": 0}
               for name in ("current", "1_30", "31_60", "61_90",
                            "over_90")}
    for row in rows:
        bucket = buckets[row["bucket"]]
        bucket["count"] += 1
        bucket["balance_cents"] += row["balance_cents"]
    return {
        "as_of": day.isoformat(),
        "total_cents": sum(r["balance_cents"] for r in rows),
        "count": len(rows),
        "buckets": [buckets[name] for name in
                    ("current", "1_30", "31_60", "61_90", "over_90")],
        "rows": rows,
    }


def expiry_report(service, within_days=7, on_date=None) -> dict:
    """Ingredient expiry alerts plus finished batches expiring soon."""
    validate_int(within_days, "within_days", minimum=0, maximum=3650)
    day = parse_date(on_date) if on_date else date.today()
    horizon = (day + timedelta(days=within_days)).isoformat()
    finished = []
    for batch in service.finished_stock():
        expiry_day = batch["expires_at"][:10]
        if expiry_day <= horizon:
            finished.append({
                **batch,
                "expired": batch["expires_at"] < day.isoformat(),
                "days_left": (parse_date(expiry_day) - day).days,
            })
    return {
        "as_of": day.isoformat(),
        "within_days": within_days,
        "ingredients": service.expiry_alerts(within_days, day),
        "finished_batches": finished,
        "finished_qty_at_risk": sum(b["qty_remaining"] for b in finished),
    }


def food_cost_report(service, target_percent=None) -> list[dict]:
    """Every active product's food cost vs target, worst first."""
    target = (service.target_food_cost_percent()
              if target_percent is None else validate_int(
                  target_percent, "target_percent",
                  minimum=1, maximum=100))
    rows = []
    for product in service.list_products(active_only=True):
        rows.append({
            "product_id": product["id"],
            "product_name": product["name"],
            "category": product["category"],
            "unit_cost_cents": product["unit_cost_cents"],
            "sale_price_cents": product["sale_price_cents"],
            "net_price_cents": product["net_price_cents"],
            "food_cost_percent_x100": product["food_cost_percent_x100"],
            "margin_cents": product["margin_cents"],
            "over_target": product["food_cost_percent_x100"] > target * 100,
        })
    rows.sort(key=lambda r: -r["food_cost_percent_x100"])
    return rows


def staff_hours(service, date_from=None, date_to=None) -> list[dict]:
    """Shift minutes and labor cost per staff member."""
    totals: dict[int, dict] = {}
    for shift in service.list_shifts(date_from=date_from, date_to=date_to):
        if shift["status"] == "cancelled":
            continue
        entry = totals.setdefault(shift["staff_id"], {
            "staff_id": shift["staff_id"],
            "staff_name": shift["staff_name"],
            "shifts": 0, "minutes": 0, "cost_cents": 0})
        entry["shifts"] += 1
        entry["minutes"] += shift["minutes"]
        entry["cost_cents"] += shift["cost_cents"]
    result = list(totals.values())
    for entry in result:
        entry["hours_x100"] = round_half_up_div(entry["minutes"] * 100, 60)
    result.sort(key=lambda r: -r["minutes"])
    return result


def customer_statement(service, customer_id) -> dict:
    """One customer's orders, sales, invoices, payments and balance."""
    customer = service.get_customer(customer_id)
    orders = service.list_cake_orders(customer_id=customer_id)
    sales = service.list_sales(customer_id=customer_id)
    invoices = service.list_invoices(customer_id=customer_id)
    payments = service.list_payments(customer_id=customer_id)
    outstanding = (
        sum(max(0, o["balance_cents"]) for o in orders
            if o["status"] != "inquiry")
        + sum(max(0, s["balance_cents"]) for s in sales
              if s["status"] == "completed")
        + sum(max(0, i["balance_cents"]) for i in invoices
              if i["status"] == "open"))
    return {
        "customer": customer,
        "cake_orders": orders,
        "sales": sales,
        "invoices": invoices,
        "payments": payments,
        "total_paid_cents": sum(
            -p["amount_cents"] if p["kind"] == "refund"
            else p["amount_cents"] for p in payments),
        "outstanding_cents": outstanding,
    }


def upcoming_cake_orders(service, days=14, on_date=None) -> list[dict]:
    """Confirmed cake orders with pickup in the next ``days`` days."""
    if not isinstance(days, int) or isinstance(days, bool) \
            or not 0 <= days <= 3650:
        raise ValidationError("days must be an integer between 0 and 3650.")
    day = parse_date(on_date) if on_date else date.today()
    horizon = (day + timedelta(days=days)).isoformat()
    return [order for order in service.list_cake_orders()
            if order["status"] in ("confirmed", "in_production", "ready")
            and day.isoformat() <= order["pickup_at"][:10] <= horizon]
