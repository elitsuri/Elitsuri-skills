"""Reports for SkiDesk Pro.  Read-only; integer cents throughout.

Revenue is cash-basis: money actually collected (payments, net of
refunds) grouped by category and day.  Deposits are liabilities, not
revenue, and are reported separately.
"""
from __future__ import annotations

from datetime import timedelta

from .domain import parse_date, parse_datetime, require_int


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def summary(self):
        settings = self.service.settings()
        counts = {}
        for table in ("customers", "staff", "equipment", "products",
                      "rentals", "service_jobs", "sales", "invoices",
                      "gift_cards"):
            counts[table] = self.store.query_one(
                f"SELECT COUNT(*) AS n FROM {table}")["n"]
        overdue = self.service.list_rentals(overdue_only=True)
        balances = self.outstanding_balances()
        return {
            "shop_name": settings.get("shop_name", "SkiDesk Pro Shop"),
            "currency": settings.get("currency", "USD"),
            "currency_symbol": settings.get("currency_symbol", "$"),
            "counts": counts,
            "equipment_by_status": self._group_count(
                "equipment", "status"),
            "rentals_by_status": self._group_count("rentals",
                                                   "status"),
            "jobs_by_status": self._group_count("service_jobs",
                                                "status"),
            "overdue_rentals": len(overdue),
            "outstanding_cents": sum(b["balance_cents"]
                                     for b in balances),
            "deposits_held_cents": self.deposits_held()["total_cents"],
            "low_stock": len(self.low_stock()),
        }

    def _group_count(self, table, column):
        rows = self.store.query(
            f"SELECT {column} AS k, COUNT(*) AS n FROM {table} "
            f"GROUP BY {column}")
        return {r["k"]: r["n"] for r in rows}

    def daily_revenue(self, days=14, end_date=None):
        """Cash collected per day per category, oldest first."""
        require_int(days, "days", minimum=1, maximum=3660)
        end = parse_date(end_date, "end_date") if end_date \
            else self.service.today()
        start = end - timedelta(days=days - 1)
        rows = self.store.query(
            "SELECT substr(created_at,1,10) AS day, ref_type, "
            "SUM(amount_cents) AS total FROM payments "
            "WHERE kind='charge' AND substr(created_at,1,10) "
            "BETWEEN ? AND ? GROUP BY day, ref_type",
            (start.isoformat(), end.isoformat()))
        by_day = {}
        for row in rows:
            by_day.setdefault(row["day"], {})[row["ref_type"]] = \
                row["total"]
        result = []
        for offset in range(days):
            day = (start + timedelta(days=offset)).isoformat()
            cats = by_day.get(day, {})
            result.append({
                "date": day,
                "rental_cents": cats.get("rental", 0),
                "job_cents": cats.get("job", 0),
                "sale_cents": cats.get("sale", 0),
                "total_cents": sum(cats.values()),
            })
        return result

    def revenue_by_category(self, start_date=None, end_date=None):
        sql = ("SELECT ref_type, SUM(amount_cents) AS total, "
               "COUNT(*) AS n FROM payments WHERE kind='charge'")
        params = []
        if start_date:
            sql += " AND substr(created_at,1,10)>=?"
            params.append(parse_date(start_date,
                                     "start_date").isoformat())
        if end_date:
            sql += " AND substr(created_at,1,10)<=?"
            params.append(parse_date(end_date, "end_date").isoformat())
        rows = self.store.query(sql + " GROUP BY ref_type", params)
        result = {r["ref_type"]: {"total_cents": r["total"],
                                  "payments": r["n"]} for r in rows}
        for category in ("rental", "job", "sale"):
            result.setdefault(category, {"total_cents": 0,
                                         "payments": 0})
        result["total_cents"] = sum(v["total_cents"]
                                    for v in result.values())
        return result

    def fleet_utilization(self, days=30, end_at=None):
        """Rented item-hours / (fleet size * window hours), plus a
        per-type breakdown.  Cancelled rentals never count."""
        require_int(days, "days", minimum=1, maximum=3660)
        end = parse_datetime(end_at, "end_at") if end_at \
            else self.service.now()
        start = end - timedelta(days=days)
        fleet = [e for e in self.service.list_equipment()
                 if e["status"] not in ("retired", "lost")]
        rows = self.store.query(
            "SELECT ri.equipment_id, e.equip_type, r.start_at, "
            "r.end_at, ri.returned_at FROM rental_items ri "
            "JOIN rentals r ON r.id=ri.rental_id "
            "JOIN equipment e ON e.id=ri.equipment_id "
            "WHERE r.status IN ('checked_out','returned')")
        rented_hours = 0.0
        by_type_hours = {}
        per_asset = {}
        for row in rows:
            r_start = max(parse_datetime(row["start_at"], "start_at"),
                          start)
            actual_end = parse_datetime(
                row["returned_at"] or row["end_at"], "end_at")
            r_end = min(actual_end, end)
            if r_end <= r_start:
                continue
            hours = (r_end - r_start).total_seconds() / 3600
            rented_hours += hours
            by_type_hours[row["equip_type"]] = \
                by_type_hours.get(row["equip_type"], 0.0) + hours
            per_asset[row["equipment_id"]] = \
                per_asset.get(row["equipment_id"], 0.0) + hours
        window_hours = days * 24
        capacity = len(fleet) * window_hours
        by_type = {}
        for equip_type in sorted({e["equip_type"] for e in fleet}):
            count = sum(1 for e in fleet
                        if e["equip_type"] == equip_type)
            hours = by_type_hours.get(equip_type, 0.0)
            by_type[equip_type] = {
                "fleet": count,
                "rented_hours": round(hours, 2),
                "utilization_pct": round(
                    100 * hours / (count * window_hours), 2)
                if count else 0.0,
            }
        return {
            "window_days": days,
            "fleet_size": len(fleet),
            "rented_hours": round(rented_hours, 2),
            "utilization_pct": round(100 * rented_hours / capacity, 2)
            if capacity else 0.0,
            "by_type": by_type,
            "most_rented": sorted(
                ({"equipment_id": eid, "rented_hours": round(h, 2)}
                 for eid, h in per_asset.items()),
                key=lambda r: -r["rented_hours"])[:10],
        }

    def overdue_rentals(self):
        rows = []
        now = self.service.now()
        for rental in self.service.list_rentals(overdue_only=True):
            end = parse_datetime(rental["end_at"], "end_at")
            customer = self.service.get_customer(
                rental["customer_id"])
            rows.append({
                "rental_id": rental["id"],
                "contract_number": rental["contract_number"],
                "customer": customer["name"],
                "phone": customer["phone"],
                "end_at": rental["end_at"],
                "hours_overdue": round(
                    (now - end).total_seconds() / 3600, 1),
                "unreturned_items": rental["unreturned_items"],
                "balance_cents": rental["balance_cents"],
                "deposit_held_cents":
                    rental["deposit_collected_cents"],
            })
        return sorted(rows, key=lambda r: -r["hours_overdue"])

    def maintenance_due(self):
        threshold = self.service._setting_int(
            "maintenance_after_rentals")
        rows = []
        for equip in self.service.list_equipment():
            if equip["status"] in ("retired", "lost"):
                continue
            if equip["rentals_since_service"] >= threshold:
                rows.append({
                    "equipment_id": equip["id"],
                    "asset_code": equip["asset_code"],
                    "equip_type": equip["equip_type"],
                    "status": equip["status"],
                    "rental_count": equip["rental_count"],
                    "rentals_since_service":
                        equip["rentals_since_service"],
                    "threshold": threshold,
                })
        return sorted(rows,
                      key=lambda r: -r["rentals_since_service"])

    def technician_workload(self):
        rows = []
        for member in self.service.list_staff():
            jobs = self.store.query(
                "SELECT status, COUNT(*) AS n, "
                "SUM(labor_minutes) AS minutes FROM service_jobs "
                "WHERE technician_id=? GROUP BY status",
                (member["id"],))
            open_jobs = sum(r["n"] for r in jobs if r["status"] in
                            ("received", "in_progress",
                             "quality_check", "ready"))
            done = sum(r["n"] for r in jobs
                       if r["status"] == "picked_up")
            minutes = sum(r["minutes"] or 0 for r in jobs
                          if r["status"] != "cancelled")
            estimated = self.store.query_one(
                "SELECT COALESCE(SUM(js.estimated_minutes),0) AS m "
                "FROM job_services js JOIN service_jobs j "
                "ON j.id=js.job_id WHERE j.technician_id=? AND "
                "j.status IN ('received','in_progress',"
                "'quality_check')", (member["id"],))["m"]
            rows.append({
                "staff_id": member["id"], "name": member["name"],
                "role": member["role"], "active": bool(member["active"]),
                "open_jobs": open_jobs, "completed_jobs": done,
                "labor_minutes": minutes,
                "estimated_open_minutes": estimated,
                "payroll_cents": (minutes * member[
                    "hourly_rate_cents"] + 30) // 60,
            })
        return rows

    def top_customers(self, limit=10):
        require_int(limit, "limit", minimum=1, maximum=10000)
        # Aggregate rentals and payments in separate subqueries so
        # the joins can never fan out and multiply a customer's
        # spend by their rental count.
        rows = self.store.query(
            "SELECT c.id, c.name, "
            "(SELECT COUNT(*) FROM rentals r "
            " WHERE r.customer_id=c.id) AS rentals, "
            "COALESCE((SELECT SUM(p.amount_cents) FROM payments p "
            " WHERE p.kind='charge' AND ("
            " (p.ref_type='rental' AND p.ref_id IN "
            "  (SELECT id FROM rentals WHERE customer_id=c.id)) OR "
            " (p.ref_type='job' AND p.ref_id IN "
            "  (SELECT id FROM service_jobs "
            "   WHERE customer_id=c.id)) OR "
            " (p.ref_type='sale' AND p.ref_id IN "
            "  (SELECT id FROM sales WHERE customer_id=c.id)))),0) "
            "AS spent FROM customers c "
            "ORDER BY spent DESC, c.id LIMIT ?", (limit,))
        return rows

    def low_stock(self):
        return [{"product_id": p["id"], "sku": p["sku"],
                 "name": p["name"], "stock": p["stock"],
                 "reorder_point": p["reorder_point"]}
                for p in self.service.list_products(
                    active_only=True, low_stock_only=True)]

    def outstanding_balances(self):
        rows = []
        for rental in self.service.list_rentals():
            if rental["status"] != "cancelled" and \
                    rental["balance_cents"] > 0:
                rows.append({"ref_type": "rental",
                             "ref_id": rental["id"],
                             "label": rental["contract_number"],
                             "customer_id": rental["customer_id"],
                             "balance_cents": rental["balance_cents"]})
        for job in self.service.list_jobs():
            if job["status"] != "cancelled" and \
                    job["balance_cents"] > 0:
                rows.append({"ref_type": "job", "ref_id": job["id"],
                             "label": job["ticket_number"],
                             "customer_id": job["customer_id"],
                             "balance_cents": job["balance_cents"]})
        for sale in self.service.list_sales():
            if sale["balance_cents"] > 0:
                rows.append({"ref_type": "sale", "ref_id": sale["id"],
                             "label": f"SALE-{sale['id']}",
                             "customer_id": sale["customer_id"],
                             "balance_cents": sale["balance_cents"]})
        return sorted(rows, key=lambda r: -r["balance_cents"])

    def deposits_held(self):
        rows = []
        for rental in self.service.list_rentals():
            held = rental["deposit_collected_cents"]
            if held > 0:
                rows.append({"rental_id": rental["id"],
                             "contract_number":
                                 rental["contract_number"],
                             "status": rental["display_status"],
                             "held_cents": held})
        return {"total_cents": sum(r["held_cents"] for r in rows),
                "rentals": rows}

    def gift_card_liability(self):
        """Outstanding redeemable value.  Expired cards are
        breakage, not liability, so they are reported separately
        and excluded from the outstanding total."""
        today = self.service.today().isoformat()
        row = self.store.query_one(
            "SELECT COALESCE(SUM(balance_cents),0) AS total, "
            "COUNT(*) AS n FROM gift_cards WHERE voided=0 AND "
            "(expires_on IS NULL OR expires_on>=?)", (today,))
        expired = self.store.query_one(
            "SELECT COALESCE(SUM(balance_cents),0) AS total, "
            "COUNT(*) AS n FROM gift_cards WHERE voided=0 AND "
            "expires_on IS NOT NULL AND expires_on<?", (today,))
        return {"outstanding_cents": row["total"],
                "active_cards": row["n"],
                "expired_cents": expired["total"],
                "expired_cards": expired["n"]}

    def equipment_profitability(self):
        rows = []
        for equip in self.service.list_equipment():
            revenue = self.store.query_one(
                "SELECT COALESCE(SUM(ri.line_total_cents),0) AS total "
                "FROM rental_items ri JOIN rentals r "
                "ON r.id=ri.rental_id WHERE ri.equipment_id=? AND "
                "r.status IN ('checked_out','returned')",
                (equip["id"],))["total"]
            rows.append({
                "equipment_id": equip["id"],
                "asset_code": equip["asset_code"],
                "equip_type": equip["equip_type"],
                "rental_count": equip["rental_count"],
                "revenue_cents": revenue,
                "purchase_cost_cents": equip["purchase_cost_cents"],
                "net_cents": revenue - equip["purchase_cost_cents"],
            })
        return sorted(rows, key=lambda r: -r["net_cents"])
