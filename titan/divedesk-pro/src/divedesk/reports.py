"""Reports for DiveDesk Pro.

Revenue is cash collected (net charge payments), grouped by the
record category; deposits are liabilities and are always reported
separately, never as revenue.
"""
from __future__ import annotations

from datetime import timedelta

from .domain import (EQUIPMENT_TYPES, OPEN_JOB_STATUSES, parse_date,
                     parse_datetime, require_int)

_CATEGORY_LABELS = {
    "rental": "rentals", "job": "workshop", "sale": "retail",
    "enrollment": "courses", "trip_booking": "trips",
    "fill": "tank_fills",
}


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def summary(self):
        svc = self.service
        today = svc.today()
        counts = {}
        for table in ("customers", "equipment", "rentals",
                      "service_jobs", "sales", "tank_fills",
                      "courses", "enrollments", "trips",
                      "trip_bookings", "gift_cards", "invoices"):
            counts[table] = self.store.query_one(
                f"SELECT COUNT(*) AS n FROM {table}")["n"]
        revenue_today = self.store.query_one(
            "SELECT COALESCE(SUM(amount_cents),0) AS total FROM "
            "payments WHERE kind='charge' AND substr(created_at,1,10)"
            "=?", (today.isoformat(),))["total"]
        return {
            "date": today.isoformat(),
            "counts": counts,
            "equipment_by_status": self._group_count(
                "equipment", "status"),
            "rentals_by_status": self._group_count(
                "rentals", "status"),
            "jobs_by_status": self._group_count(
                "service_jobs", "status"),
            "overdue_rentals": len(self.overdue_rentals()),
            "service_due": len(self.service_due()),
            "tank_tests_due": len(self.tank_tests_due()),
            "revenue_today_cents": revenue_today,
            "outstanding_cents": sum(
                row["balance_cents"]
                for row in self.outstanding_balances()),
            "deposits_held_cents":
                self.deposits_held()["total_cents"],
            "gift_card_liability_cents":
                self.gift_card_liability()["liability_cents"],
            "low_stock": len(self.low_stock()),
        }

    def _group_count(self, table, column):
        return {row[column]: row["n"] for row in self.store.query(
            f"SELECT {column}, COUNT(*) AS n FROM {table} "
            f"GROUP BY {column}")}

    def daily_revenue(self, days=14, end_date=None):
        require_int(days, "days", minimum=1, maximum=366)
        end = parse_date(end_date, "end_date") if end_date \
            else self.service.today()
        result = []
        for offset in range(days - 1, -1, -1):
            day = end - timedelta(days=offset)
            rows = self.store.query(
                "SELECT ref_type, SUM(amount_cents) AS total FROM "
                "payments WHERE kind='charge' AND "
                "substr(created_at,1,10)=? GROUP BY ref_type",
                (day.isoformat(),))
            by_category = {_CATEGORY_LABELS.get(r["ref_type"],
                                                r["ref_type"]):
                           r["total"] for r in rows}
            result.append({
                "date": day.isoformat(),
                "total_cents": sum(by_category.values()),
                "by_category": by_category,
            })
        return result

    def revenue_by_category(self, start_date=None, end_date=None):
        sql = ("SELECT ref_type, SUM(amount_cents) AS total, "
               "COUNT(*) AS payments FROM payments WHERE "
               "kind='charge'")
        params = []
        if start_date:
            sql += " AND substr(created_at,1,10)>=?"
            params.append(parse_date(start_date,
                                     "start_date").isoformat())
        if end_date:
            sql += " AND substr(created_at,1,10)<=?"
            params.append(parse_date(end_date,
                                     "end_date").isoformat())
        sql += " GROUP BY ref_type"
        result = {_CATEGORY_LABELS[label]: 0
                  for label in _CATEGORY_LABELS}
        for row in self.store.query(sql, params):
            result[_CATEGORY_LABELS.get(row["ref_type"],
                                        row["ref_type"])] = \
                row["total"]
        result["total_cents"] = sum(result.values())
        return result

    def fleet_utilization(self, days=30, end_at=None):
        """Rented item-days / available item-days over the window,
        overall and per equipment type. Retired/lost gear is
        excluded from the denominator."""
        require_int(days, "days", minimum=1, maximum=3660)
        end = parse_datetime(end_at, "end_at") if end_at \
            else self.service.now()
        start = end - timedelta(days=days)
        fleet = [e for e in self.service.list_equipment()
                 if e["status"] not in ("retired", "lost")]
        items = self.store.query(
            "SELECT i.equipment_id, r.start_at, r.end_at, "
            "r.checked_out_at, i.returned_at FROM rental_items i "
            "JOIN rentals r ON r.id=i.rental_id WHERE r.status IN "
            "('checked_out','returned')")
        rented_seconds = {}
        for item in items:
            out_at = parse_datetime(
                item["checked_out_at"] or item["start_at"],
                "checked_out_at")
            back_at = parse_datetime(
                item["returned_at"] or item["end_at"], "returned_at")
            overlap_start = max(out_at, start)
            overlap_end = min(back_at, end)
            seconds = max(0, (overlap_end - overlap_start)
                          .total_seconds())
            rented_seconds[item["equipment_id"]] = \
                rented_seconds.get(item["equipment_id"], 0) + seconds
        window_seconds = days * 86400

        def bucket(rows):
            capacity = len(rows) * window_seconds
            used = sum(rented_seconds.get(e["id"], 0) for e in rows)
            return {
                "equipment": len(rows),
                "rented_days_x100": int(used * 100 // 86400),
                "utilization_bps": int(used * 10000 // capacity)
                if capacity else 0,
            }

        by_type = {}
        for equip_type in EQUIPMENT_TYPES:
            rows = [e for e in fleet
                    if e["equip_type"] == equip_type]
            if rows:
                by_type[equip_type] = bucket(rows)
        return {"days": days, "overall": bucket(fleet),
                "by_type": by_type}

    def overdue_rentals(self):
        result = []
        for rental in self.service.list_rentals(overdue_only=True):
            customer = self.service.get_customer(
                rental["customer_id"])
            result.append({
                "rental_id": rental["id"],
                "contract_number": rental["contract_number"],
                "customer_id": customer["id"],
                "customer_name": customer["name"],
                "phone": customer["phone"],
                "email": customer["email"],
                "end_at": rental["end_at"],
                "items_out": [i["asset_code"]
                              for i in rental["items"]
                              if not i["returned_at"]],
                "balance_cents": rental["balance_cents"],
            })
        return result

    def service_due(self, within_days=30):
        """Gear past (or near) its annual service date, plus gear
        past the rental-count maintenance interval."""
        require_int(within_days, "within_days", minimum=0,
                    maximum=3650)
        today = self.service.today()
        horizon = today + timedelta(days=within_days)
        interval = self.service._setting_int(
            "maintenance_after_rentals")
        result = []
        for equip in self.service.list_equipment():
            if equip["status"] in ("retired", "lost"):
                continue
            reasons = []
            due = equip["service_due_on"]
            if due and parse_date(due, "service_due_on") <= horizon:
                reasons.append(
                    "service_overdue" if parse_date(
                        due, "service_due_on") < today
                    else "service_due_soon")
            if equip["equip_type"] in ("bcd", "regulator",
                                       "dive_computer") and not due:
                reasons.append("no_service_record")
            if equip["rentals_since_service"] >= interval:
                reasons.append("rental_interval_reached")
            if reasons:
                result.append({
                    "equipment_id": equip["id"],
                    "asset_code": equip["asset_code"],
                    "equip_type": equip["equip_type"],
                    "status": equip["status"],
                    "service_due_on": due,
                    "rentals_since_service":
                        equip["rentals_since_service"],
                    "reasons": reasons,
                })
        return result

    def tank_tests_due(self, within_days=60):
        """Tanks whose VIP/hydro expires within the window (or has
        already expired / is unrecorded)."""
        require_int(within_days, "within_days", minimum=0,
                    maximum=3650)
        today = self.service.today()
        horizon = today + timedelta(days=within_days)
        result = []
        for equip in self.service.list_equipment(equip_type="tank"):
            if equip["status"] in ("retired", "lost"):
                continue
            issues = []
            for field, label in (("vip_expires_on", "vip"),
                                 ("hydro_expires_on", "hydro")):
                value = equip[field]
                if not value:
                    issues.append(f"{label}_unrecorded")
                elif parse_date(value, field) < today:
                    issues.append(f"{label}_expired")
                elif parse_date(value, field) <= horizon:
                    issues.append(f"{label}_due_soon")
            if issues:
                result.append({
                    "equipment_id": equip["id"],
                    "asset_code": equip["asset_code"],
                    "status": equip["status"],
                    "vip_expires_on": equip["vip_expires_on"],
                    "hydro_expires_on": equip["hydro_expires_on"],
                    "issues": issues,
                })
        return result

    def fill_station_log(self, days=30):
        require_int(days, "days", minimum=1, maximum=3660)
        since = (self.service.today()
                 - timedelta(days=days - 1)).isoformat()
        rows = self.store.query(
            "SELECT gas_type, COUNT(*) AS fills, "
            "SUM(total_cents) AS total_cents FROM tank_fills "
            "WHERE status='completed' AND "
            "substr(created_at,1,10)>=? GROUP BY gas_type",
            (since,))
        by_gas = {row["gas_type"]: {"fills": row["fills"],
                                    "total_cents":
                                        row["total_cents"]}
                  for row in rows}
        return {"days": days, "by_gas": by_gas,
                "total_fills": sum(v["fills"]
                                   for v in by_gas.values()),
                "total_cents": sum(v["total_cents"]
                                   for v in by_gas.values())}

    def technician_workload(self):
        placeholders = ",".join("?" * len(OPEN_JOB_STATUSES))
        result = []
        for staff in self.service.list_staff():
            open_jobs = self.store.query_one(
                f"SELECT COUNT(*) AS n FROM service_jobs WHERE "
                f"technician_id=? AND status IN ({placeholders})",
                (staff["id"], *OPEN_JOB_STATUSES))["n"]
            labor = self.store.query_one(
                "SELECT COALESCE(SUM(labor_minutes),0) AS minutes "
                "FROM service_jobs WHERE technician_id=?",
                (staff["id"],))["minutes"]
            if open_jobs or labor:
                result.append({
                    "staff_id": staff["id"], "name": staff["name"],
                    "role": staff["role"], "open_jobs": open_jobs,
                    "labor_minutes": labor,
                })
        return result

    def payroll(self):
        """Labor minutes x hourly rate per staff member (integer
        cents, rounded half-up per person), plus instructor/guide
        session counts for course and trip pay review."""
        result = []
        for staff in self.service.list_staff():
            labor = self.store.query_one(
                "SELECT COALESCE(SUM(labor_minutes),0) AS minutes "
                "FROM service_jobs WHERE technician_id=?",
                (staff["id"],))["minutes"]
            sessions = self.store.query_one(
                "SELECT COUNT(*) AS n FROM course_sessions s JOIN "
                "courses c ON c.id=s.course_id WHERE "
                "c.instructor_id=?", (staff["id"],))["n"]
            trips_led = self.store.query_one(
                "SELECT COUNT(*) AS n FROM trips WHERE guide_id=? "
                "AND status='completed'", (staff["id"],))["n"]
            pay = (labor * staff["hourly_rate_cents"] + 30) // 60 \
                if labor else 0
            result.append({
                "staff_id": staff["id"], "name": staff["name"],
                "role": staff["role"],
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "labor_minutes": labor,
                "labor_pay_cents": pay,
                "course_sessions": sessions,
                "trips_led": trips_led,
            })
        return {"staff": result,
                "total_labor_pay_cents": sum(
                    r["labor_pay_cents"] for r in result)}

    def top_customers(self, limit=10):
        require_int(limit, "limit", minimum=1, maximum=1000)
        rows = self.store.query(
            "SELECT c.id, c.name, c.cert_level, "
            "COALESCE(SUM(p.amount_cents),0) AS spent_cents "
            "FROM customers c LEFT JOIN payments p ON "
            "p.kind='charge' AND ((p.ref_type='rental' AND p.ref_id "
            "IN (SELECT id FROM rentals WHERE customer_id=c.id)) "
            "OR (p.ref_type='job' AND p.ref_id IN (SELECT id FROM "
            "service_jobs WHERE customer_id=c.id)) OR "
            "(p.ref_type='sale' AND p.ref_id IN (SELECT id FROM "
            "sales WHERE customer_id=c.id)) OR "
            "(p.ref_type='enrollment' AND p.ref_id IN (SELECT id "
            "FROM enrollments WHERE customer_id=c.id)) OR "
            "(p.ref_type='trip_booking' AND p.ref_id IN (SELECT id "
            "FROM trip_bookings WHERE customer_id=c.id)) OR "
            "(p.ref_type='fill' AND p.ref_id IN (SELECT id FROM "
            "tank_fills WHERE customer_id=c.id))) "
            "GROUP BY c.id ORDER BY spent_cents DESC, c.name "
            "LIMIT ?", (limit,))
        return rows

    def low_stock(self):
        return self.service.list_products(low_stock_only=True)

    def outstanding_balances(self):
        svc = self.service
        result = []
        sources = (
            ("rental", svc.list_rentals()),
            ("job", svc.list_jobs()),
            ("sale", svc.list_sales()),
            ("enrollment", svc.list_enrollments()),
            ("trip_booking", svc.list_bookings()),
            ("fill", svc.list_fills()),
        )
        for ref_type, records in sources:
            for record in records:
                # Cancelled records are not receivables, but a
                # RETURNED rental with damage/late charges is:
                # its balance stays outstanding until paid.
                if record["status"] in ("cancelled",
                                        "cancelled_weather",
                                        "dropped"):
                    continue
                if record["balance_cents"] > 0:
                    result.append({
                        "ref_type": ref_type,
                        "ref_id": record["id"],
                        "customer_id": record.get("customer_id"),
                        "status": record["status"],
                        "total_cents": record["total_cents"]
                        - record.get("returned_value_cents", 0),
                        "paid_cents": record["paid_cents"],
                        "balance_cents": record["balance_cents"],
                    })
        result.sort(key=lambda r: -r["balance_cents"])
        return result

    def deposits_held(self):
        rows = []
        total = 0
        for rental in self.service.list_rentals():
            held = rental["deposit_collected_cents"]
            if held > 0:
                rows.append({
                    "rental_id": rental["id"],
                    "contract_number": rental["contract_number"],
                    "customer_id": rental["customer_id"],
                    "status": rental["status"],
                    "held_cents": held,
                })
                total += held
        return {"rentals": rows, "total_cents": total}

    def gift_card_liability(self):
        today = self.service.today().isoformat()
        liability = self.store.query_one(
            "SELECT COALESCE(SUM(balance_cents),0) AS total FROM "
            "gift_cards WHERE voided=0 AND (expires_on IS NULL OR "
            "expires_on>=?)", (today,))["total"]
        breakage = self.store.query_one(
            "SELECT COALESCE(SUM(balance_cents),0) AS total FROM "
            "gift_cards WHERE voided=1 OR (expires_on IS NOT NULL "
            "AND expires_on<?)", (today,))["total"]
        return {"liability_cents": liability,
                "breakage_cents": breakage}

    def equipment_profitability(self):
        result = []
        for equip in self.service.list_equipment():
            revenue = self.store.query_one(
                "SELECT COALESCE(SUM(line_total_cents),0) AS total "
                "FROM rental_items i JOIN rentals r "
                "ON r.id=i.rental_id WHERE i.equipment_id=? AND "
                "r.status!='cancelled'", (equip["id"],))["total"]
            result.append({
                "equipment_id": equip["id"],
                "asset_code": equip["asset_code"],
                "equip_type": equip["equip_type"],
                "rental_count": equip["rental_count"],
                "rental_revenue_cents": revenue,
                "purchase_cost_cents": equip["purchase_cost_cents"],
                "net_cents": revenue - equip["purchase_cost_cents"],
            })
        result.sort(key=lambda r: -r["net_cents"])
        return result

    def course_fill_rates(self):
        result = []
        for course in self.service.list_courses():
            result.append({
                "course_id": course["id"], "code": course["code"],
                "level": course["level"],
                "capacity": course["capacity"],
                "enrolled": course["enrolled_count"],
                "seats_left": course["seats_left"],
                "fill_bps": course["enrolled_count"] * 10000
                // course["capacity"] if course["capacity"] else 0,
            })
        return result

    def trip_occupancy(self):
        result = []
        for trip in self.service.list_trips():
            result.append({
                "trip_id": trip["id"], "title": trip["title"],
                "status": trip["status"],
                "capacity": trip["capacity"],
                "booked_seats": trip["booked_seats"],
                "seats_left": trip["seats_left"],
                "occupancy_bps": trip["booked_seats"] * 10000
                // trip["capacity"] if trip["capacity"] else 0,
            })
        return result
