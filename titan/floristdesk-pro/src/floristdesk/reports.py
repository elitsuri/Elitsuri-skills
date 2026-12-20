"""Owner reports for FloristDesk Pro (read-only, exact cents)."""

from __future__ import annotations

from datetime import date, timedelta

from . import domain as d
from .errors import ValidationError
from .services import FloristService


def _period(since, until):
    end = d.parse_date(until) if until is not None else date.today()
    start = d.parse_date(since) if since is not None else end
    if start > end:
        raise ValidationError("since must not be after until.")
    return start, end


def sales_report(service: FloristService, *, since=None, until=None) -> dict:
    """POS sales + delivered/picked-up orders in a period.

    Sales are counted on sold_on; orders on their scheduled date once
    delivered or picked up (cancelled/draft orders never count).
    """
    start, end = _period(since, until)
    sales = [s for s in service.list_sales(since=start, until=end)
             if s["status"] == "completed"]
    orders = [o for o in service.list_orders(
        since=start, until=end + timedelta(days=1))
        if o["status"] in ("delivered", "picked_up")]
    by_day: dict[str, dict] = {}
    for sale in sales:
        bucket = by_day.setdefault(sale["sold_on"], {
            "date": sale["sold_on"], "sales_count": 0, "orders_count": 0,
            "gross_cents": 0, "net_cents": 0, "vat_cents": 0})
        bucket["sales_count"] += 1
        bucket["gross_cents"] += sale["gross_cents"]
        bucket["net_cents"] += sale["net_cents"]
        bucket["vat_cents"] += sale["vat_cents"]
    for order in orders:
        day = order["scheduled_at"][:10]
        bucket = by_day.setdefault(day, {
            "date": day, "sales_count": 0, "orders_count": 0,
            "gross_cents": 0, "net_cents": 0, "vat_cents": 0})
        bucket["orders_count"] += 1
        bucket["gross_cents"] += order["gross_cents"]
        bucket["net_cents"] += order["net_cents"]
        bucket["vat_cents"] += order["vat_cents"]
    days = [by_day[key] for key in sorted(by_day)]
    return {
        "since": start.isoformat(), "until": end.isoformat(),
        "sales_count": len(sales), "orders_count": len(orders),
        "gross_cents": sum(x["gross_cents"] for x in days),
        "net_cents": sum(x["net_cents"] for x in days),
        "vat_cents": sum(x["vat_cents"] for x in days),
        "by_day": days,
    }


def daily_report(service: FloristService, *, on=None) -> dict:
    day = d.parse_date(on) if on is not None else date.today()
    report = sales_report(service, since=day, until=day)
    report["date"] = day.isoformat()
    todays_orders = service.list_orders(
        since=day, until=day + timedelta(days=1))
    report["orders_scheduled"] = len(todays_orders)
    report["orders_by_status"] = {}
    for order in todays_orders:
        report["orders_by_status"][order["status"]] = (
            report["orders_by_status"].get(order["status"], 0) + 1)
    report["waste"] = waste_report(service, since=day, until=day)
    report["alerts"] = {
        "low_stock": len(service.stock_alerts(on=day)["low_stock"]),
        "expiring_soon": len(
            service.stock_alerts(on=day)["expiring_soon"]),
        "expired": len(service.stock_alerts(on=day)["expired"]),
    }
    return report


def waste_report(service: FloristService, *, since=None, until=None) -> dict:
    """Waste stems/cost and waste % of stems received in the period."""
    start, end = _period(since, until)
    waste = service.list_waste(since=start, until=end)
    received = service.store.query_one(
        "SELECT COALESCE(SUM(qty_received), 0) AS stems, "
        "COALESCE(SUM(qty_received * unit_cost_cents), 0) AS cost "
        "FROM flower_batches WHERE received_on BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()))
    by_reason: dict[str, dict] = {}
    by_variety: dict[str, dict] = {}
    for row in waste:
        bucket = by_reason.setdefault(row["reason"], {
            "reason": row["reason"], "stems": 0, "cost_cents": 0})
        bucket["stems"] += row["stems"]
        bucket["cost_cents"] += row["cost_cents"]
        bucket = by_variety.setdefault(row["variety_name"], {
            "variety_name": row["variety_name"], "stems": 0,
            "cost_cents": 0})
        bucket["stems"] += row["stems"]
        bucket["cost_cents"] += row["cost_cents"]
    wasted = sum(row["stems"] for row in waste)
    return {
        "since": start.isoformat(), "until": end.isoformat(),
        "wasted_stems": wasted,
        "waste_cost_cents": sum(row["cost_cents"] for row in waste),
        "received_stems": received["stems"],
        "received_cost_cents": received["cost"],
        "waste_percent_x100": d.waste_percent_x100(
            wasted, received["stems"]),
        "by_reason": sorted(by_reason.values(),
                            key=lambda r: -r["stems"]),
        "by_variety": sorted(by_variety.values(),
                             key=lambda r: -r["stems"]),
    }


def expiry_risk_report(service: FloristService, *, within_days=2,
                       on=None) -> dict:
    """Value of stock expiring soon (or already expired), by variety."""
    day = d.parse_date(on) if on is not None else date.today()
    d.validate_int(within_days, "within_days", minimum=0, maximum=3650)
    batches = [b for b in service.list_batches(on=day)
               if b["days_left"] <= within_days]
    by_variety: dict[int, dict] = {}
    for batch in batches:
        bucket = by_variety.setdefault(batch["variety_id"], {
            "variety_id": batch["variety_id"],
            "variety_name": batch["variety_name"],
            "color": batch["variety_color"], "stems": 0,
            "value_cents": 0, "earliest_expiry": batch["expires_on"]})
        bucket["stems"] += batch["qty_remaining"]
        bucket["value_cents"] += (batch["qty_remaining"]
                                  * batch["unit_cost_cents"])
        bucket["earliest_expiry"] = min(bucket["earliest_expiry"],
                                        batch["expires_on"])
    return {
        "on": day.isoformat(), "within_days": within_days,
        "stems_at_risk": sum(b["qty_remaining"] for b in batches),
        "value_at_risk_cents": sum(
            b["qty_remaining"] * b["unit_cost_cents"] for b in batches),
        "expired_stems": sum(b["qty_remaining"] for b in batches
                             if b["expired"]),
        "by_variety": sorted(by_variety.values(),
                             key=lambda r: -r["value_cents"]),
        "batches": batches,
    }


def delivery_load_report(service: FloristService, *, on=None) -> dict:
    """Booked vs capacity per slot and per driver for one date."""
    day = d.parse_date(on) if on is not None else date.today()
    slots = service.list_delivery_slots(slot_date=day)
    orders = [o for o in service.list_orders(
        since=day, until=day + timedelta(days=1),
        fulfillment="delivery") if o["status"] != "cancelled"]
    by_driver: dict = {}
    for order in orders:
        key = order["driver_id"]
        bucket = by_driver.setdefault(key, {
            "driver_id": key, "driver_name": None, "deliveries": 0,
            "gross_cents": 0})
        bucket["deliveries"] += 1
        bucket["gross_cents"] += order["gross_cents"]
    for bucket in by_driver.values():
        if bucket["driver_id"] is not None:
            bucket["driver_name"] = service.get_staff(
                bucket["driver_id"])["name"]
    return {
        "date": day.isoformat(),
        "slots": slots,
        "total_capacity": sum(s["capacity"] for s in slots),
        "total_booked": sum(s["booked"] for s in slots),
        "deliveries": len(orders),
        "unassigned": sum(1 for o in orders if o["driver_id"] is None),
        "by_driver": sorted(by_driver.values(),
                            key=lambda r: -r["deliveries"]),
    }


def production_sheet(service: FloristService, *, on=None) -> dict:
    """Orders to produce on a date, with aggregate stem needs."""
    day = d.parse_date(on) if on is not None else date.today()
    orders = [o for o in service.list_orders(
        since=day, until=day + timedelta(days=1))
        if o["status"] in ("confirmed", "in_production")]
    needs: dict[int, dict] = {}
    for order in orders:
        if order["stock_consumed"]:
            continue
        for variety_id, stems in service._order_stem_requirements(
                order["id"]).items():
            variety = service.get_variety(variety_id)
            bucket = needs.setdefault(variety_id, {
                "variety_id": variety_id, "variety_name": variety["name"],
                "color": variety["color"], "needed_stems": 0,
                "usable_stems": service.usable_stems(variety_id, on=day)})
            bucket["needed_stems"] += stems
    for bucket in needs.values():
        bucket["shortfall_stems"] = max(
            0, bucket["needed_stems"] - bucket["usable_stems"])
    return {"date": day.isoformat(), "orders": orders,
            "stem_needs": sorted(needs.values(),
                                 key=lambda r: r["variety_name"]),
            "has_shortfall": any(b["shortfall_stems"] for b in needs.values())}


def top_arrangements(service: FloristService, *, since=None, until=None,
                     limit=10) -> list[dict]:
    """Best sellers by quantity across completed sales + live orders."""
    start, end = _period(since, until)
    d.validate_int(limit, "limit", minimum=1, maximum=1000)
    totals: dict[int, dict] = {}

    def add(arrangement_id, description, qty, gross):
        if arrangement_id is None:
            return
        bucket = totals.setdefault(arrangement_id, {
            "arrangement_id": arrangement_id, "name": description,
            "qty": 0, "gross_cents": 0})
        bucket["qty"] += qty
        bucket["gross_cents"] += gross

    for sale in service.list_sales(since=start, until=end):
        if sale["status"] != "completed":
            continue
        for line in sale["lines"]:
            add(line["arrangement_id"], line["description"], line["qty"],
                line["line_gross_cents"])
    for order in service.list_orders(since=start,
                                     until=end + timedelta(days=1)):
        if order["status"] in ("draft", "cancelled"):
            continue
        for line in order["lines"]:
            add(line["arrangement_id"], line["description"], line["qty"],
                line["line_gross_cents"])
    return sorted(totals.values(),
                  key=lambda r: (-r["qty"], -r["gross_cents"]))[:limit]


def arrears_aging_report(service: FloristService, *, on=None) -> dict:
    day = d.parse_date(on) if on is not None else date.today()
    rows = service.arrears(on=day)
    buckets = {name: {"bucket": name, "invoices": 0, "entries": 0,
                      "balance_cents": 0}
               for name in ("current", "1_30", "31_60", "61_90", "over_90")}
    by_customer: dict[int, dict] = {}
    for row in rows:
        buckets[row["bucket"]]["invoices"] += 1
        buckets[row["bucket"]]["entries"] += 1
        buckets[row["bucket"]]["balance_cents"] += row["balance_cents"]
        bucket = by_customer.setdefault(row["customer_id"], {
            "customer_id": row["customer_id"],
            "customer_name": row["customer_name"], "invoices": 0,
            "balance_cents": 0, "oldest_days_overdue": row["days_overdue"]})
        bucket["invoices"] += 1
        bucket["balance_cents"] += row["balance_cents"]
        bucket["oldest_days_overdue"] = max(bucket["oldest_days_overdue"],
                                            row["days_overdue"])
    return {
        "on": day.isoformat(),
        "total_balance_cents": sum(r["balance_cents"] for r in rows),
        "open_invoices": len(rows),
        "open_entries": len(rows),
        "buckets": list(buckets.values()),
        "by_customer": sorted(by_customer.values(),
                              key=lambda r: -r["balance_cents"]),
        "invoices": rows,
    }


def subscription_due_report(service: FloristService, *, on=None,
                            within_days=7) -> dict:
    day = d.parse_date(on) if on is not None else date.today()
    d.validate_int(within_days, "within_days", minimum=0, maximum=366)
    horizon = d.add_days(day, within_days)
    due = []
    for sub in service.list_subscriptions(status="active"):
        if d.parse_date(sub["next_due_on"]) <= horizon and (
                sub["end_on"] is None
                or sub["next_due_on"] <= sub["end_on"]):
            row = dict(sub)
            row["overdue"] = sub["next_due_on"] < day.isoformat()
            due.append(row)
    return {"on": day.isoformat(), "within_days": within_days,
            "due": due, "due_count": len(due)}


def staff_hours_report(service: FloristService, *, since=None,
                       until=None) -> dict:
    start, end = _period(since, until)
    shifts = [s for s in service.list_shifts(
        since=start, until=end + timedelta(days=1))
        if s["status"] != "cancelled"]
    by_staff: dict[int, dict] = {}
    for shift in shifts:
        minutes = int((d.parse_datetime(shift["end_at"])
                       - d.parse_datetime(shift["start_at"])
                       ).total_seconds() // 60)
        bucket = by_staff.setdefault(shift["staff_id"], {
            "staff_id": shift["staff_id"], "staff_name": shift["staff_name"],
            "shifts": 0, "minutes": 0, "labor_cost_cents": 0})
        bucket["shifts"] += 1
        bucket["minutes"] += minutes
        bucket["labor_cost_cents"] += shift["labor_cost_cents"]
    return {"since": start.isoformat(), "until": end.isoformat(),
            "by_staff": sorted(by_staff.values(),
                               key=lambda r: r["staff_name"]),
            "total_labor_cost_cents": sum(
                b["labor_cost_cents"] for b in by_staff.values())}


def dashboard(service: FloristService, *, on=None) -> dict:
    day = d.parse_date(on) if on is not None else date.today()
    alerts = service.stock_alerts(on=day)
    return {
        "date": day.isoformat(),
        "today": daily_report(service, on=day),
        "production": production_sheet(service, on=day),
        "delivery_load": delivery_load_report(service, on=day),
        "low_stock": alerts["low_stock"],
        "expiring_soon": alerts["expiring_soon"],
        "expired": alerts["expired"],
        "arrears_total_cents": arrears_aging_report(
            service, on=day)["total_balance_cents"],
        "subscriptions_due": subscription_due_report(
            service, on=day)["due"],
        "occasions_upcoming": service.upcoming_occasions(
            within_days=14, on=day),
    }
