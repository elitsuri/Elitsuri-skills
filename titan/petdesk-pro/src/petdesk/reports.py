"""Owner reports for PetDesk Pro (read-only aggregations)."""
from __future__ import annotations

from datetime import date, timedelta

from . import domain as d


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _range(self, date_from, date_to):
        end = d.parse_date(date_to) if date_to else date.today()
        start = d.parse_date(date_from) if date_from else end - timedelta(days=29)
        if start > end:
            raise d.ValidationError("date_from is after date_to.")
        return start, end

    def summary(self, on=None):
        on = d.parse_date(on) if on else date.today()
        today = on.isoformat()
        revenue_today = self.store.query_one(
            "SELECT COALESCE(SUM(gross_cents),0) AS gross, COUNT(*) AS n "
            "FROM invoices WHERE issued_on=? AND status<>'void'",
            (today,))
        appts_today = self.store.query(
            "SELECT status, COUNT(*) AS n FROM appointments "
            "WHERE date(starts_at)=? GROUP BY status", (today,))
        open_invoices = self.store.query_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(gross_cents-paid_cents),0) "
            "AS balance FROM invoices WHERE status='open'")
        return {
            "date": today,
            "revenue_today_cents": revenue_today["gross"],
            "invoices_today": revenue_today["n"],
            "appointments_today": {r["status"]: r["n"] for r in appts_today},
            "open_invoices": open_invoices["n"],
            "open_balance_cents": open_invoices["balance"],
            "customers": self.store.query_one(
                "SELECT COUNT(*) AS n FROM customers WHERE active=1")["n"],
            "pets": self.store.query_one(
                "SELECT COUNT(*) AS n FROM pets WHERE active=1")["n"],
            "low_stock_products": len(self.service.low_stock()),
            "expired_batches": len(self.service.expired_batches(on)),
            "expiring_vaccinations_30d": len(
                self.service.expiring_vaccinations(30, on)),
            "overdue_vaccinations": sum(
                1 for r in self.service.expiring_vaccinations(30, on)
                if r["overdue"]),
            "vaccinations_expiring_soon_30d": sum(
                1 for r in self.service.expiring_vaccinations(30, on)
                if not r["overdue"]),
            "kennels_occupied": sum(
                1 for k in self.service.kennel_occupancy(on) if k["occupied"]),
            "kennels_total": len(self.service.list_kennels(active_only=True)),
        }

    def revenue(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        rows = self.store.query(
            "SELECT kind, COUNT(*) AS invoices, SUM(gross_cents) AS gross, "
            "SUM(net_cents) AS net, SUM(vat_cents) AS vat, "
            "SUM(paid_cents) AS paid FROM invoices WHERE status<>'void' "
            "AND issued_on BETWEEN ? AND ? GROUP BY kind ORDER BY kind",
            (start.isoformat(), end.isoformat()))
        totals = {"invoices": 0, "gross_cents": 0, "net_cents": 0,
                  "vat_cents": 0, "paid_cents": 0}
        by_kind = {}
        for row in rows:
            by_kind[row["kind"]] = {
                "invoices": row["invoices"], "gross_cents": row["gross"],
                "net_cents": row["net"], "vat_cents": row["vat"],
                "paid_cents": row["paid"]}
            totals["invoices"] += row["invoices"]
            totals["gross_cents"] += row["gross"]
            totals["net_cents"] += row["net"]
            totals["vat_cents"] += row["vat"]
            totals["paid_cents"] += row["paid"]
        daily = self.store.query(
            "SELECT issued_on, SUM(gross_cents) AS gross FROM invoices "
            "WHERE status<>'void' AND issued_on BETWEEN ? AND ? "
            "GROUP BY issued_on ORDER BY issued_on",
            (start.isoformat(), end.isoformat()))
        return {"from": start.isoformat(), "to": end.isoformat(),
                "by_kind": by_kind, "totals": totals,
                "daily": [{"date": r["issued_on"],
                           "gross_cents": r["gross"]} for r in daily]}

    def revenue_by_service(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        return self.store.query(
            "SELECT s.id AS service_id, s.name AS service_name, "
            "SUM(l.qty) AS qty, SUM(l.line_gross_cents) AS gross_cents "
            "FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id "
            "JOIN grooming_services s ON s.id=l.service_id "
            "WHERE i.status<>'void' AND i.issued_on BETWEEN ? AND ? "
            "GROUP BY s.id ORDER BY gross_cents DESC",
            (start.isoformat(), end.isoformat()))

    def revenue_by_product(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        return self.store.query(
            "SELECT p.id AS product_id, p.name AS product_name, "
            "p.category, SUM(l.qty) AS qty, "
            "SUM(l.line_gross_cents) AS gross_cents "
            "FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id "
            "JOIN products p ON p.id=l.product_id "
            "WHERE i.status<>'void' AND i.issued_on BETWEEN ? AND ? "
            "GROUP BY p.id ORDER BY gross_cents DESC",
            (start.isoformat(), end.isoformat()))

    def groomer_utilization(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        rows = self.store.query(
            "SELECT st.id AS staff_id, st.name AS staff_name, "
            "COUNT(a.id) AS appointments, "
            "COALESCE(SUM(CASE WHEN a.status IN ('cancelled','no_show') "
            "THEN 0 ELSE a.duration_minutes END),0) AS booked_minutes, "
            "COALESCE(SUM(CASE WHEN a.status IN ('checked_out','done') "
            "THEN a.gross_cents ELSE 0 END),0) AS completed_gross_cents, "
            "COALESCE(SUM(CASE WHEN a.status='no_show' THEN 1 ELSE 0 END),0) "
            "AS no_shows, "
            "COALESCE(SUM(CASE WHEN a.status='cancelled' THEN 1 ELSE 0 "
            "END),0) AS cancellations "
            "FROM staff st LEFT JOIN appointments a ON a.groomer_id=st.id "
            "AND date(a.starts_at) BETWEEN ? AND ? "
            "WHERE st.active=1 GROUP BY st.id ORDER BY booked_minutes DESC",
            (start.isoformat(), end.isoformat()))
        for row in rows:
            shifts = self.store.query(
                "SELECT start_time, end_time FROM shifts WHERE staff_id=? "
                "AND work_date BETWEEN ? AND ? AND status='assigned'",
                (row["staff_id"], start.isoformat(), end.isoformat()))
            shift_minutes = sum(
                d.time_to_minutes(s["end_time"]) -
                d.time_to_minutes(s["start_time"]) for s in shifts)
            row["shift_minutes"] = shift_minutes
            row["utilization_percent_x100"] = (
                d.round_half_up_div(row["booked_minutes"] * 10000,
                                    shift_minutes)
                if shift_minutes else None)
        return rows

    def arrears(self, on=None):
        on = d.parse_date(on) if on else date.today()
        rows = self.store.query(
            "SELECT i.id AS invoice_id, i.customer_id, c.name AS "
            "customer_name, c.phone AS customer_phone, i.kind, "
            "i.issued_on, i.due_on, i.gross_cents, i.paid_cents, "
            "(i.gross_cents-i.paid_cents) AS balance_cents "
            "FROM invoices i LEFT JOIN customers c ON c.id=i.customer_id "
            "WHERE i.status='open' ORDER BY i.due_on, i.id")
        buckets = {"not_due": 0, "1_30": 0, "31_60": 0, "61_90": 0,
                   "over_90": 0}
        for row in rows:
            due = d.parse_date(row["due_on"]) if row["due_on"] else on
            overdue = (on - due).days
            row["days_overdue"] = max(0, overdue)
            if overdue <= 0:
                bucket = "not_due"
            elif overdue <= 30:
                bucket = "1_30"
            elif overdue <= 60:
                bucket = "31_60"
            elif overdue <= 90:
                bucket = "61_90"
            else:
                bucket = "over_90"
            row["bucket"] = bucket
            buckets[bucket] += row["balance_cents"]
        return {"as_of": on.isoformat(), "invoices": rows,
                "buckets_cents": buckets,
                "total_cents": sum(buckets.values())}

    def top_customers(self, limit=10, date_from=None, date_to=None):
        limit = d.validate_int(limit, "limit", minimum=1, maximum=1000)
        start, end = self._range(date_from, date_to)
        return self.store.query(
            "SELECT c.id AS customer_id, c.name AS customer_name, "
            "COUNT(i.id) AS invoices, SUM(i.gross_cents) AS gross_cents, "
            "c.loyalty_points, c.no_show_count "
            "FROM invoices i JOIN customers c ON c.id=i.customer_id "
            "WHERE i.status<>'void' AND i.issued_on BETWEEN ? AND ? "
            "GROUP BY c.id ORDER BY gross_cents DESC LIMIT ?",
            (start.isoformat(), end.isoformat(), limit))

    def top_pets(self, limit=10):
        limit = d.validate_int(limit, "limit", minimum=1, maximum=1000)
        return self.store.query(
            "SELECT p.id AS pet_id, p.name AS pet_name, p.species, "
            "c.name AS customer_name, COUNT(a.id) AS appointments, "
            "COALESCE(SUM(a.gross_cents),0) AS grooming_gross_cents "
            "FROM pets p JOIN customers c ON c.id=p.customer_id "
            "LEFT JOIN appointments a ON a.pet_id=p.id AND a.status="
            "'checked_out' GROUP BY p.id "
            "ORDER BY grooming_gross_cents DESC, appointments DESC LIMIT ?",
            (limit,))

    def inventory_health(self, within_days=30, on=None):
        on = d.parse_date(on) if on else date.today()
        products = self.service.list_products(active_only=True)
        stock_value = 0
        for batch in self.service.list_batches():
            stock_value += batch["qty_remaining"] * batch["unit_cost_cents"]
        waste = self.store.query_one(
            "SELECT COUNT(*) AS records, COALESCE(SUM(qty),0) AS qty, "
            "COALESCE(SUM(cost_cents),0) AS cost_cents FROM waste_records")
        return {
            "as_of": on.isoformat(),
            "products": len(products),
            "stock_units": sum(p["stock_qty"] for p in products),
            "sellable_units": sum(p["sellable_qty"] for p in products),
            "expired_units": sum(p["expired_qty"] for p in products),
            "stock_cost_value_cents": stock_value,
            "low_stock": [p for p in products
                          if p["sellable_qty"] <= p["low_stock_qty"]],
            "expiring_batches": self.service.expiring_batches(within_days, on),
            "expired_batches": self.service.expired_batches(on),
            "waste": waste,
        }

    def vaccination_report(self, within_days=30, on=None):
        rows = self.service.expiring_vaccinations(within_days, on)
        overdue = [r for r in rows if r["overdue"]]
        soon = [r for r in rows if not r["overdue"]]
        return {"within_days": within_days,
                "overdue": overdue, "overdue_count": len(overdue),
                "expiring_soon": soon, "expiring_soon_count": len(soon),
                "total_count": len(rows)}

    def appointment_outcomes(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        rows = self.store.query(
            "SELECT status, COUNT(*) AS n, "
            "COALESCE(SUM(gross_cents),0) AS gross_cents, "
            "COALESCE(SUM(cancellation_fee_cents),0) AS fees_cents "
            "FROM appointments WHERE date(starts_at) BETWEEN ? AND ? "
            "GROUP BY status", (start.isoformat(), end.isoformat()))
        by_status = {r["status"]: {"count": r["n"],
                                   "gross_cents": r["gross_cents"],
                                   "fees_cents": r["fees_cents"]}
                     for r in rows}
        total = sum(v["count"] for v in by_status.values())
        finished = sum(by_status.get(s, {}).get("count", 0)
                       for s in ("checked_out", "cancelled", "no_show"))
        no_shows = by_status.get("no_show", {}).get("count", 0)
        return {"from": start.isoformat(), "to": end.isoformat(),
                "by_status": by_status, "total": total,
                "no_show_rate_percent_x100": (
                    d.round_half_up_div(no_shows * 10000, finished)
                    if finished else None)}

    def boarding_report(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        rows = self.store.query(
            "SELECT status, COUNT(*) AS stays, "
            "COALESCE(SUM(nights),0) AS nights, "
            "COALESCE(SUM(gross_cents),0) AS gross_cents "
            "FROM boarding_stays WHERE checkin_date BETWEEN ? AND ? "
            "GROUP BY status", (start.isoformat(), end.isoformat()))
        return {"from": start.isoformat(), "to": end.isoformat(),
                "by_status": {r["status"]: {"stays": r["stays"],
                                            "nights": r["nights"],
                                            "gross_cents": r["gross_cents"]}
                              for r in rows},
                "occupancy_today": self.service.kennel_occupancy()}
