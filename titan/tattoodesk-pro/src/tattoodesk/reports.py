"""Reports for TattooDesk Pro. Rates always carry honest n/N.

Collected money = payments (net of refunds) + forfeited deposits:
a forfeited deposit is income the studio keeps, while a refunded
deposit was never counted. Commission payroll is prorated by
payments whose paid_on falls in the period, so commission lands in
the period the cash was collected (refunds claw back in theirs).
"""
from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

from .domain import bps_of, parse_date, parse_datetime
from .errors import ValidationError


def _rate(n, d):
    return {"n": n, "N": d, "percent": round(100.0 * n / d, 1) if d else None}


class Reports:
    def __init__(self, service):
        self.svc = service
        self.store = service.store

    def _range(self, date_from, date_to):
        start = parse_date(date_from, "from") if date_from else None
        end = parse_date(date_to, "to") if date_to else None
        if start and end and start > end:
            raise ValidationError("from must not be after to")
        return start, end

    def _in_range(self, day, start, end):
        return (start is None or day >= start) and (end is None or day <= end)

    def _forfeited_cents(self, start=None, end=None):
        total = 0
        for row in self.store.all("deposit_ledger", "kind='forfeited'"):
            if self._in_range(parse_date(row["created_at"][:10]), start, end):
                total += -row["amount_cents"]
        return total

    def summary(self):
        svc = self.svc
        appointments = self.store.all("appointments")
        invoices = [i for i in self.store.all("invoices")
                    if i["status"] != "void"]
        payments = self.store.all("payments")
        return {
            "business_name": svc.store.get_setting("business_name"),
            "currency": svc.store.get_setting("currency", "USD"),
            "clients": len(self.store.all("clients", "active=1")),
            "artists": len(self.store.all("artists", "active=1")),
            "stations": len(self.store.all("stations", "active=1")),
            "services": len(self.store.all("services", "active=1")),
            "products": len(self.store.all("products", "active=1")),
            "appointments_total": len(appointments),
            "appointments_scheduled": sum(
                1 for a in appointments if a["status"] == "scheduled"),
            "appointments_completed": sum(
                1 for a in appointments if a["status"] == "completed"),
            "invoices_total_cents": sum(i["total_cents"] for i in invoices),
            "collected_cents": sum(p["amount_cents"] for p in payments)
            + self._forfeited_cents(),
            "forfeited_deposits_cents": self._forfeited_cents(),
            "outstanding_cents": sum(
                i["total_cents"] - svc.invoice_paid_cents(i["id"])
                for i in invoices),
            "deposits_held_cents": sum(
                r["amount_cents"] for r in self.store.all("deposit_ledger")),
            "low_stock_items": len(svc.low_stock()),
            "followups_pending": len(self.store.all(
                "followups", "status='pending'")),
            "incidents_open": len(self.store.all("incidents", "resolved=0")),
        }

    def revenue(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        invoices = [i for i in self.store.all("invoices")
                    if i["status"] != "void"
                    and self._in_range(parse_date(i["issued_on"]), start, end)]
        payments = [p for p in self.store.all("payments")
                    if self._in_range(parse_date(p["paid_on"]), start, end)]
        by_method = {}
        for p in payments:
            by_method[p["method"]] = by_method.get(p["method"], 0) \
                + p["amount_cents"]
        forfeited = self._forfeited_cents(start, end)
        if forfeited:
            by_method["deposit_forfeiture"] = forfeited
        return {
            "from": start.isoformat() if start else "",
            "to": end.isoformat() if end else "",
            "invoice_count": len(invoices),
            "invoiced_cents": sum(i["total_cents"] for i in invoices),
            "vat_cents": sum(i["vat_cents"] for i in invoices),
            "collected_cents": sum(p["amount_cents"] for p in payments)
            + forfeited,
            "forfeited_deposits_cents": forfeited,
            "collected_by_method": by_method,
            "outstanding_cents": sum(
                i["total_cents"] - self.svc.invoice_paid_cents(i["id"])
                for i in invoices),
        }

    def artist_utilization(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        rows = []
        for artist in self.store.all("artists", "active=1", order="name"):
            appts = [a for a in self.store.all(
                "appointments", "artist_id=?", (artist["id"],))
                if self._in_range(parse_datetime(a["starts_at"]).date(),
                                  start, end)]
            booked = [a for a in appts if a["status"] in
                      ("scheduled", "completed")]
            minutes = sum(int((parse_datetime(a["ends_at"])
                               - parse_datetime(a["starts_at"])
                               ).total_seconds() // 60) for a in booked)
            rows.append({
                "artist_id": artist["id"], "name": artist["name"],
                "appointments": len(appts), "booked_minutes": minutes,
                "completed": sum(1 for a in appts
                                 if a["status"] == "completed"),
                "no_shows": sum(1 for a in appts if a["status"] == "no_show"),
            })
        return {"artists": rows}

    def no_show_rate(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        appts = [a for a in self.store.all("appointments")
                 if self._in_range(parse_datetime(a["starts_at"]).date(),
                                   start, end)]
        decided = [a for a in appts if a["status"] in
                   ("completed", "no_show", "cancelled")]
        return {
            "no_show": _rate(sum(1 for a in appts if a["status"] == "no_show"),
                             len(decided)),
            "cancelled": _rate(
                sum(1 for a in appts if a["status"] == "cancelled"),
                len(decided)),
            "completed": _rate(
                sum(1 for a in appts if a["status"] == "completed"),
                len(decided)),
        }

    def deposit_forfeitures(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        rows = [r for r in self.store.all("deposit_ledger")
                if self._in_range(parse_date(r["created_at"][:10]), start, end)]
        by_kind = {}
        for r in rows:
            by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + r["amount_cents"]
        return {"by_kind_cents": by_kind,
                "forfeited_cents": -by_kind.get("forfeited", 0),
                "held_cents": sum(r["amount_cents"]
                                  for r in self.store.all("deposit_ledger"))}

    def service_mix(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        appts = [a for a in self.store.all("appointments")
                 if a["status"] == "completed"
                 and self._in_range(parse_datetime(a["starts_at"]).date(),
                                    start, end)]
        services = {s["id"]: s for s in self.store.all("services")}
        by_kind, by_service = {}, {}
        for a in appts:
            service = services.get(a["service_id"])
            kind = service["kind"] if service else "unknown"
            by_kind[kind] = by_kind.get(kind, 0) + 1
            name = service["name"] if service else "unknown"
            by_service[name] = by_service.get(name, 0) + 1
        return {"completed_total": len(appts), "by_kind": by_kind,
                "by_service": by_service}

    def commission_payroll(self, date_from=None, date_to=None):
        """Commission on invoice lines tagged with an artist, prorated
        by each payment collected in the period (by paid_on, not the
        invoice issue date). Refund rows are negative payments, so a
        refund claws commission back in the period it is paid out.
        Void invoices are included: their reversal rows net against
        the original payments in whichever periods they fall."""
        start, end = self._range(date_from, date_to)
        payments = [p for p in self.store.all("payments")
                    if p["invoice_id"] is not None
                    and self._in_range(parse_date(p["paid_on"]), start, end)]
        rows = []
        for artist in self.store.all("artists", order="name"):
            lines_by_invoice = {}
            for line in self.store.all("invoice_lines", "artist_id=?",
                                       (artist["id"],)):
                lines_by_invoice.setdefault(line["invoice_id"], []).append(line)
            gross_fraction = Fraction(0)
            for payment in payments:
                lines = lines_by_invoice.get(payment["invoice_id"])
                if not lines:
                    continue
                invoice = self.store.get("invoices", payment["invoice_id"])
                if not invoice or invoice["total_cents"] <= 0:
                    continue
                for line in lines:
                    gross_fraction += Fraction(
                        line["line_total_cents"] * payment["amount_cents"],
                        invoice["total_cents"])
            gross = int(gross_fraction)  # truncate toward zero
            commission = bps_of(abs(gross), artist["commission_bps"])
            if gross < 0:
                commission = -commission
            rows.append({
                "artist_id": artist["id"], "name": artist["name"],
                "commission_bps": artist["commission_bps"],
                "collected_gross_cents": gross,
                "commission_cents": commission,
            })
        return {"artists": rows,
                "total_commission_cents": sum(r["commission_cents"]
                                              for r in rows)}

    def compliance(self, within_days=30):
        svc = self.svc
        today = svc.today()
        horizon = today + timedelta(days=within_days)
        expiring, expired = [], []
        for artist in self.store.all("artists", "active=1"):
            for label, field in (("license", "license_expires_on"),
                                 ("bloodborne", "bloodborne_expires_on"),
                                 ("first_aid", "first_aid_expires_on")):
                expires = parse_date(artist[field])
                item = {"type": f"artist_{label}", "name": artist["name"],
                        "expires_on": artist[field]}
                if expires is None or expires < today:
                    expired.append(item)
                elif expires <= horizon:
                    expiring.append(item)
        for client in self.store.all("clients", "active=1"):
            expires = parse_date(client["consent_expires_on"])
            item = {"type": "client_consent", "name": client["name"],
                    "expires_on": client["consent_expires_on"]}
            if expires is None or expires < today:
                expired.append(item)
            elif expires <= horizon:
                expiring.append(item)
        stations = []
        for station in self.store.all("stations", "active=1"):
            status = svc.station_compliance(station, today)
            stations.append({"station": station["name"], **status})
        return {"within_days": within_days, "expired_or_missing": expired,
                "expiring_soon": expiring, "stations": stations,
                "blocked_stations": [s for s in stations if not s["ok"]]}

    def followups_due(self, within_days=7):
        today = self.svc.today()
        horizon = today + timedelta(days=within_days)
        clients = {c["id"]: c["name"] for c in self.store.all("clients")}
        rows = []
        for f in self.store.all("followups", "status='pending'",
                                order="due_on, id"):
            due = parse_date(f["due_on"])
            if due <= horizon:
                rows.append({**f, "client_name": clients.get(f["client_id"], ""),
                             "overdue": due < today})
        return {"within_days": within_days, "due": rows,
                "overdue_count": sum(1 for r in rows if r["overdue"])}

    def inventory(self):
        products = self.store.all("products", "active=1", order="category, name")
        return {"products": products,
                "low_stock": self.svc.low_stock(),
                "stock_value_cents": sum(p["stock_qty"] * p["cost_cents"]
                                         for p in products),
                "retail_value_cents": sum(p["stock_qty"] * p["price_cents"]
                                          for p in products)}

    def client_balances(self):
        rows = []
        for client in self.store.all("clients", order="name"):
            invoices = [i for i in self.store.all(
                "invoices", "client_id=?", (client["id"],))
                if i["status"] != "void"]
            balance = sum(i["total_cents"]
                          - self.svc.invoice_paid_cents(i["id"])
                          for i in invoices)
            if balance:
                rows.append({"client_id": client["id"], "name": client["name"],
                             "balance_cents": balance,
                             "open_invoices": sum(
                                 1 for i in invoices
                                 if i["status"] != "paid")})
        return {"clients": rows,
                "total_balance_cents": sum(r["balance_cents"] for r in rows)}
