"""Read-only reports for LaundryDesk Pro.

Money figures are integer cents. Rates/averages are ``None`` (not a
fake zero) when there is no denominator. Revenue is recognised from
payments actually collected (cash/card/bank), refunds subtracted;
account charges count when settled, package sales when sold.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from . import domain as d


class Reports:
    def __init__(self, service):
        self.svc = service
        self.store = service.store

    def _orders(self):
        return self.store.all("orders")

    def summary(self):
        svc = self.svc
        orders = self._orders()
        by_status = {status: 0 for status in d.ORDER_STATUSES}
        for order in orders:
            by_status[order["status"]] += 1
        now = svc.now()
        overdue = [o for o in orders if svc._order_overdue(o, now)]
        ready = [o for o in orders if o["status"] == "ready"]
        payments = self.store.all("payments")
        refunds = self.store.all("refunds")
        collected = sum(p["amount_cents"] for p in payments
                        if p["method"] in ("cash", "card",
                                           "bank-transfer"))
        refunded = sum(r["amount_cents"] for r in refunds)
        payouts = sum(p["amount_cents"]
                      for p in self.store.all("payouts"))
        customers = self.store.all("customers")
        return {
            "business_name": svc.settings()["business_name"],
            "currency": svc.settings()["currency"],
            "customers": len([c for c in customers
                              if c.get("active", True)]),
            "orders_total": len(orders),
            "orders_by_status": by_status,
            "orders_in_shop": sum(by_status[s]
                                  for s in d.ACTIVE_ORDER_STATUSES),
            "overdue_orders": len(overdue),
            "ready_unclaimed": len(ready),
            "unclaimed_past_free_storage": len(svc.unclaimed_orders()),
            "collected_cents": collected,
            "refunded_cents": refunded,
            "payouts_cents": payouts,
            "net_collected_cents": collected - refunded - payouts,
            "open_balance_cents": sum(
                svc.order_balance_due(o) for o in orders
                if o["status"] not in ("cancelled", "disposed")),
            "account_owed_cents": sum(
                c["account_balance_cents"] for c in customers),
            "package_credit_outstanding_cents": sum(
                p["balance_cents"] for p in self.store.all("packages")
                if p["status"] == "active"),
            "machines_blocked": [
                {"id": m["id"], "name": m["name"],
                 "reason": svc.machine_block_reason(m)}
                for m in self.store.all("machines")
                if svc.machine_block_reason(m)],
            "low_stock_items": len(svc.list_inventory(
                low_stock_only=True)),
            "open_claims": len([c for c in self.store.all("claims")
                                if c["status"] in ("open",
                                                   "investigating",
                                                   "approved")]),
        }

    def revenue_by_service(self, since=None, until=None):
        """Garment-line revenue by service for orders taken in window
        (cancelled orders excluded)."""
        since_date = d.parse_date(since, "since", required=False)
        until_date = d.parse_date(until, "until", required=False)
        totals = {service: {"service_type": service, "lines": 0,
                            "pieces": 0, "revenue_cents": 0}
                  for service in d.SERVICE_TYPES}
        orders = {o["id"]: o for o in self._orders()}
        for garment in self.store.all("garments"):
            order = orders.get(garment["order_id"])
            if order is None or order["status"] == "cancelled":
                continue
            day = d.parse_timestamp(order["intake_at"]).date()
            if since_date and day < since_date:
                continue
            if until_date and day > until_date:
                continue
            row = totals[garment["service_type"]]
            row["lines"] += 1
            row["pieces"] += garment["quantity"]
            row["revenue_cents"] += garment["line_total_cents"]
        return [totals[s] for s in d.SERVICE_TYPES]

    def revenue_by_day(self, days=30):
        d.require_int(days, "days", 1, 3660)
        today = self.svc.today()
        start = today - timedelta(days=days - 1)
        collected = defaultdict(int)
        refunded = defaultdict(int)
        paid_out = defaultdict(int)
        orders_in = defaultdict(int)
        for payment in self.store.all("payments"):
            if payment["method"] not in ("cash", "card",
                                         "bank-transfer"):
                continue
            day = d.parse_timestamp(
                payment["created_at"]).astimezone(
                    self.svc._tz()).date()
            collected[day] += payment["amount_cents"]
        for refund in self.store.all("refunds"):
            day = d.parse_timestamp(refund["created_at"]).astimezone(
                self.svc._tz()).date()
            refunded[day] += refund["amount_cents"]
        for payout in self.store.all("payouts"):
            day = d.parse_timestamp(payout["created_at"]).astimezone(
                self.svc._tz()).date()
            paid_out[day] += payout["amount_cents"]
        for order in self._orders():
            day = d.parse_timestamp(order["intake_at"]).astimezone(
                self.svc._tz()).date()
            orders_in[day] += 1
        rows = []
        for offset in range(days):
            day = start + timedelta(days=offset)
            rows.append({
                "date": day.isoformat(),
                "orders_in": orders_in.get(day, 0),
                "collected_cents": collected.get(day, 0),
                "refunded_cents": refunded.get(day, 0),
                "payouts_cents": paid_out.get(day, 0),
                "net_cents": collected.get(day, 0)
                - refunded.get(day, 0) - paid_out.get(day, 0)})
        return rows

    def turnaround(self):
        """Intake -> ready hours for orders that reached ready, and
        on-time rate against the promised time."""
        hours = []
        on_time = 0
        late = 0
        for order in self._orders():
            if not order["ready_at"]:
                continue
            intake = d.parse_timestamp(order["intake_at"])
            ready = d.parse_timestamp(order["ready_at"])
            promised = d.parse_timestamp(order["promised_at"])
            hours.append((ready - intake).total_seconds() / 3600)
            if ready <= promised:
                on_time += 1
            else:
                late += 1
        total = on_time + late
        return {
            "orders_measured": total,
            "average_hours": (round(sum(hours) / len(hours), 2)
                              if hours else None),
            "fastest_hours": round(min(hours), 2) if hours else None,
            "slowest_hours": round(max(hours), 2) if hours else None,
            "on_time": on_time, "late": late,
            "on_time_rate": (round(on_time / total, 4)
                             if total else None),
        }

    def overdue_orders(self):
        return self.svc.list_orders(overdue_only=True)

    def unclaimed(self):
        return self.svc.unclaimed_orders()

    def machine_utilization(self):
        rows = []
        loads = self.store.all("loads")
        for machine in self.store.all("machines"):
            machine_loads = [l for l in loads
                             if l["machine_id"] == machine["id"]]
            completed = [l for l in machine_loads
                         if l["status"] == "completed"]
            avg_fill = None
            if completed and machine["capacity_grams"]:
                avg_fill = round(
                    sum(l["total_weight_grams"] for l in completed)
                    / (len(completed) * machine["capacity_grams"]), 4)
            rows.append({
                "machine_id": machine["id"], "name": machine["name"],
                "kind": machine["kind"], "status": machine["status"],
                "capacity_grams": machine["capacity_grams"],
                "cycles": machine["cycles"],
                "total_load_grams": machine["total_load_grams"],
                "loads_planned": len([l for l in machine_loads
                                      if l["status"] == "planned"]),
                "loads_running": len([l for l in machine_loads
                                      if l["status"] == "running"]),
                "loads_completed": len(completed),
                "average_fill_rate": avg_fill,
                "block_reason": self.svc.machine_block_reason(machine),
            })
        return rows

    def top_customers(self, limit=10):
        d.require_int(limit, "limit", 1, 1000)
        spent = defaultdict(int)
        order_count = defaultdict(int)
        for payment in self.store.all("payments"):
            if payment["method"] in ("cash", "card", "bank-transfer"):
                spent[payment["customer_id"]] += payment["amount_cents"]
        for refund in self.store.all("refunds"):
            if refund["method"] != "account":
                spent[refund["customer_id"]] -= refund["amount_cents"]
        for payout in self.store.all("payouts"):
            spent[payout["customer_id"]] -= payout["amount_cents"]
        for order in self._orders():
            if order["status"] != "cancelled":
                order_count[order["customer_id"]] += 1
        rows = []
        for customer in self.store.all("customers"):
            rows.append({
                "customer_id": customer["id"],
                "name": customer["name"],
                "orders": order_count.get(customer["id"], 0),
                "spent_cents": spent.get(customer["id"], 0),
                "account_balance_cents":
                    customer["account_balance_cents"],
                "loyalty_points": customer["loyalty_points"]})
        rows.sort(key=lambda r: (-r["spent_cents"], r["customer_id"]))
        return rows[:limit]

    def claims_summary(self):
        claims = self.store.all("claims")
        by_status = {status: 0 for status in d.CLAIM_STATUSES}
        by_kind = {kind: 0 for kind in d.CLAIM_KINDS}
        for claim in claims:
            by_status[claim["status"]] += 1
            by_kind[claim["kind"]] += 1
        return {
            "total": len(claims), "by_status": by_status,
            "by_kind": by_kind,
            "claimed_cents": sum(c["claimed_cents"] for c in claims),
            "approved_cents": sum(c["approved_cents"] for c in claims),
            "paid_cents": sum(c["paid_cents"] for c in claims),
        }

    def low_stock(self):
        return self.svc.list_inventory(low_stock_only=True)

    def end_of_day(self, on_date=None):
        """Cash/card reconciliation for one day."""
        day = d.parse_date(on_date, "on_date", required=False) \
            or self.svc.today()
        tz = self.svc._tz()

        def same_day(iso):
            return d.parse_timestamp(iso).astimezone(tz).date() == day

        by_method = {method: 0 for method in d.PAYMENT_METHODS}
        by_kind = {kind: 0 for kind in d.PAYMENT_KINDS}
        payments = [p for p in self.store.all("payments")
                    if same_day(p["created_at"])]
        for payment in payments:
            by_method[payment["method"]] += payment["amount_cents"]
            by_kind[payment["kind"]] += payment["amount_cents"]
        refunds = [r for r in self.store.all("refunds")
                   if same_day(r["created_at"])]
        refund_by_method = defaultdict(int)
        for refund in refunds:
            refund_by_method[refund["method"]] += refund["amount_cents"]
        payouts = [p for p in self.store.all("payouts")
                   if same_day(p["created_at"])]
        payout_by_method = defaultdict(int)
        for payout in payouts:
            payout_by_method[payout["method"]] += payout["amount_cents"]
        orders_in = [o for o in self._orders()
                     if same_day(o["intake_at"])]
        orders_out = [o for o in self._orders()
                      if o["completed_at"]
                      and same_day(o["completed_at"])
                      and o["status"] in ("picked-up", "delivered")]
        cash_in = (by_method["cash"]
                   - refund_by_method.get("cash", 0)
                   - payout_by_method.get("cash", 0))
        return {
            "date": day.isoformat(),
            "orders_in": len(orders_in),
            "orders_completed": len(orders_out),
            "payments_count": len(payments),
            "by_method_cents": by_method,
            "by_kind_cents": by_kind,
            "refunds_count": len(refunds),
            "refunded_cents": sum(r["amount_cents"] for r in refunds),
            "payouts_count": len(payouts),
            "payouts_cents": sum(p["amount_cents"] for p in payouts),
            "payouts_by_method_cents": dict(payout_by_method),
            "cash_expected_cents": cash_in,
            "net_collected_cents": (
                by_method["cash"] + by_method["card"]
                + by_method["bank-transfer"]
                - sum(r["amount_cents"] for r in refunds
                      if r["method"] != "account")
                - sum(p["amount_cents"] for p in payouts)),
        }

    def staff_productivity(self):
        return self.svc.payroll()

    def delivery_routes(self, on_date=None):
        """Scheduled stops grouped by zone for a day (route planning)."""
        stops = self.svc.list_deliveries(on_date=on_date)
        groups = {}
        for stop in stops:
            key = stop["zone"] or "(no zone)"
            groups.setdefault(key, []).append(stop)
        return [{"zone": zone, "stops": len(items),
                 "deliveries": items}
                for zone, items in sorted(groups.items())]
