"""Read-only reports for SpaDesk Pro.

Revenue is recognized from invoices (net of tax), excluding void
and written-off invoices; ``net_cents`` is invoiced revenue and
``net_after_refunds_cents`` subtracts refunds against those
invoices, so a fully refunded sale does not keep inflating the
headline. Gift-card issuance is a liability, never revenue; money
collected excludes payments on void invoices (cancellation
settlement re-records any retained fee on its own fee invoice, so
nothing is double-counted). Summary and liability reports share
one definition of outstanding credits / gift-card liability.
"""
from __future__ import annotations

from datetime import timedelta

from . import domain as d
from .errors import ValidationError


class Reports:
    def __init__(self, service):
        self.svc = service
        self.store = service.store

    def _period(self, from_dt, to_dt, now):
        now = self.svc._now(now)
        start = d.parse_datetime(from_dt, "from_dt") if from_dt \
            else now - timedelta(days=30)
        end = d.parse_datetime(to_dt, "to_dt") if to_dt else now
        if end <= start:
            raise ValidationError("to_dt must be after from_dt.")
        return start, end

    def summary(self, now=None):
        now = self.svc._now(now)
        today = d.fmt_date(now.date())
        with self.store.read() as conn:
            def count(sql, params=()):
                return conn.execute(sql, params).fetchone()[0]

            def total(sql, params=()):
                return conn.execute(sql, params).fetchone()[0] or 0

            return {
                "spa_name": self.svc._settings(conn)["spa_name"],
                "as_of": d.fmt_dt(now),
                "clients_active": count(
                    "SELECT COUNT(*) FROM clients WHERE "
                    "status='active'"),
                "therapists_active": count(
                    "SELECT COUNT(*) FROM therapists WHERE "
                    "status='active'"),
                "rooms_active": count(
                    "SELECT COUNT(*) FROM rooms WHERE active=1"),
                "appointments_today": count(
                    "SELECT COUNT(*) FROM appointments WHERE "
                    "substr(starts_at,1,10)=? AND status IN "
                    "('booked','checked_in','completed')", (today,)),
                "appointments_upcoming": count(
                    "SELECT COUNT(*) FROM appointments WHERE "
                    "starts_at>=? AND status='booked'",
                    (d.fmt_dt(now),)),
                "waitlist_waiting": count(
                    "SELECT COUNT(*) FROM waitlist WHERE "
                    "status='waiting'"),
                "open_invoice_balance_cents": total(
                    "SELECT SUM(i.total_cents - COALESCE(("
                    "SELECT SUM(CASE WHEN p.kind='payment' "
                    "THEN p.amount_cents ELSE -p.amount_cents END) "
                    "FROM payments p WHERE p.invoice_id=i.id),0)) "
                    "FROM invoices i WHERE i.status IN "
                    "('open','partial')"),
                "package_credits_outstanding": total(
                    "SELECT SUM(bal) FROM (SELECT "
                    "SUM(cl.delta) AS bal FROM credit_ledger cl "
                    "JOIN client_packages cp "
                    "ON cp.id=cl.client_package_id WHERE cp.status "
                    "IN ('active','frozen','exhausted') GROUP BY "
                    "cl.client_package_id) WHERE bal>0"),
                "gift_card_liability_cents": total(
                    "SELECT SUM(balance_cents) FROM gift_cards WHERE "
                    "status IN ('active','expired') AND "
                    "balance_cents>0"),
                "low_stock_products": count(
                    "SELECT COUNT(*) FROM products WHERE active=1 "
                    "AND stock<=low_stock_threshold"),
            }

    def revenue(self, from_dt=None, to_dt=None, now=None):
        start, end = self._period(from_dt, to_dt, now)
        with self.store.read() as conn:
            rows = conn.execute(
                "SELECT kind, COUNT(*) AS invoices, "
                "SUM(net_cents) AS net, SUM(tax_cents) AS tax, "
                "SUM(total_cents) AS gross FROM invoices "
                "WHERE status NOT IN ('void','written_off') AND "
                "issued_at>=? AND issued_at<? "
                "GROUP BY kind ORDER BY kind",
                (d.fmt_dt(start), d.fmt_dt(end))).fetchall()
            by_kind = {r["kind"]: {
                "invoices": r["invoices"], "net_cents": r["net"] or 0,
                "tax_cents": r["tax"] or 0,
                "gross_cents": r["gross"] or 0,
                "refunds_gross_cents": 0,
                "net_after_refunds_cents": r["net"] or 0}
                for r in rows}
            # Refunds against invoices issued in the period (whenever
            # the refund itself happened), split net/tax by each
            # invoice's own proportions.
            refund_rows = conn.execute(
                "SELECT i.kind, i.net_cents, i.total_cents, "
                "SUM(p.amount_cents) AS refunded FROM payments p "
                "JOIN invoices i ON i.id=p.invoice_id WHERE "
                "p.kind='refund' AND i.status NOT IN "
                "('void','written_off') AND i.issued_at>=? AND "
                "i.issued_at<? GROUP BY i.id",
                (d.fmt_dt(start), d.fmt_dt(end))).fetchall()
            refunds_net = 0
            refunds_gross_against_period = 0
            for r in refund_rows:
                refunded = r["refunded"] or 0
                net_part = d.round_half_up_div(
                    refunded * r["net_cents"], r["total_cents"]) \
                    if r["total_cents"] else 0
                refunds_net += net_part
                refunds_gross_against_period += refunded
                entry = by_kind.get(r["kind"])
                if entry is not None:
                    entry["refunds_gross_cents"] += refunded
                    entry["net_after_refunds_cents"] -= net_part
            collected = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN p.kind='payment' "
                "THEN p.amount_cents ELSE -p.amount_cents END),0) "
                "FROM payments p JOIN invoices i ON i.id=p.invoice_id "
                "WHERE i.status!='void' AND p.created_at>=? AND "
                "p.created_at<?",
                (d.fmt_dt(start), d.fmt_dt(end))).fetchone()[0]
            refunds = conn.execute(
                "SELECT COALESCE(SUM(p.amount_cents),0) FROM payments p "
                "JOIN invoices i ON i.id=p.invoice_id WHERE "
                "i.status!='void' AND p.kind='refund' AND "
                "p.created_at>=? AND p.created_at<?",
                (d.fmt_dt(start), d.fmt_dt(end))).fetchone()[0]
            written_off = conn.execute(
                "SELECT COALESCE(SUM(total_cents),0) FROM invoices "
                "WHERE status='written_off' AND issued_at>=? AND "
                "issued_at<?",
                (d.fmt_dt(start), d.fmt_dt(end))).fetchone()[0]
            net_total = sum(v["net_cents"] for v in by_kind.values())
            gross_total = sum(v["gross_cents"]
                              for v in by_kind.values())
            return {
                "from": d.fmt_dt(start), "to": d.fmt_dt(end),
                "by_kind": by_kind,
                "net_cents": net_total,
                "tax_cents": sum(v["tax_cents"]
                                 for v in by_kind.values()),
                "gross_cents": gross_total,
                "net_after_refunds_cents": net_total - refunds_net,
                "gross_after_refunds_cents":
                    gross_total - refunds_gross_against_period,
                "collected_cents": collected,
                "refunds_cents": refunds,
                "written_off_gross_cents": written_off,
            }

    def arrears(self, now=None):
        """Open balances aged by days since due date."""
        now = self.svc._now(now)
        buckets = {"current": 0, "1_30": 0, "31_60": 0, "61_90": 0,
                   "over_90": 0}
        details = []
        for invoice in self.svc.list_invoices():
            if invoice["status"] not in ("open", "partial"):
                continue
            balance = invoice["balance_cents"]
            if balance <= 0:
                continue
            due = d.parse_date(invoice["due_on"], "due_on",
                               required=False) or now.date()
            age = (now.date() - due).days
            if age <= 0:
                bucket = "current"
            elif age <= 30:
                bucket = "1_30"
            elif age <= 60:
                bucket = "31_60"
            elif age <= 90:
                bucket = "61_90"
            else:
                bucket = "over_90"
            buckets[bucket] += balance
            details.append({
                "invoice_id": invoice["id"],
                "client_id": invoice["client_id"],
                "kind": invoice["kind"], "due_on": invoice["due_on"],
                "age_days": max(age, 0), "bucket": bucket,
                "balance_cents": balance})
        details.sort(key=lambda x: -x["age_days"])
        return {"as_of": d.fmt_dt(now), "buckets": buckets,
                "total_cents": sum(buckets.values()),
                "invoices": details}

    def _utilization(self, from_dt, to_dt, now, group_column,
                     name_table, label):
        start, end = self._period(from_dt, to_dt, now)
        period_minutes = (end - start).total_seconds() / 60
        with self.store.read() as conn:
            if group_column == "therapist":
                rows = conn.execute(
                    "SELECT t.id, t.name, a.starts_at, a.buffer_end_at, "
                    "a.status FROM therapists t LEFT JOIN appointments a "
                    "ON (a.therapist_id=t.id OR a.therapist2_id=t.id) "
                    "AND a.starts_at>=? AND a.starts_at<? AND a.status "
                    "IN ('booked','checked_in','completed') "
                    "ORDER BY t.name",
                    (d.fmt_dt(start), d.fmt_dt(end))).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT r.id, r.name, a.starts_at, a.buffer_end_at, "
                    f"a.status FROM {name_table} r LEFT JOIN "
                    f"appointments a ON a.{group_column}=r.id AND "
                    "a.starts_at>=? AND a.starts_at<? AND a.status IN "
                    "('booked','checked_in','completed') ORDER BY r.name",
                    (d.fmt_dt(start), d.fmt_dt(end))).fetchall()
            grouped = {}
            for row in rows:
                entry = grouped.setdefault(row["id"], {
                    f"{label}_id": row["id"], "name": row["name"],
                    "appointments": 0, "booked_minutes": 0,
                    "completed": 0})
                if row["starts_at"]:
                    minutes = (d.parse_datetime(row["buffer_end_at"])
                               - d.parse_datetime(row["starts_at"])
                               ).total_seconds() / 60
                    entry["appointments"] += 1
                    entry["booked_minutes"] += int(minutes)
                    if row["status"] == "completed":
                        entry["completed"] += 1
            for entry in grouped.values():
                entry["utilization_bps"] = int(round(
                    entry["booked_minutes"] * 10000 / period_minutes)) \
                    if period_minutes else 0
            return {"from": d.fmt_dt(start), "to": d.fmt_dt(end),
                    "period_minutes": int(period_minutes),
                    label + "s": list(grouped.values())}

    def room_utilization(self, from_dt=None, to_dt=None, now=None):
        return self._utilization(from_dt, to_dt, now, "room_id",
                                 "rooms", "room")

    def therapist_utilization(self, from_dt=None, to_dt=None, now=None):
        return self._utilization(from_dt, to_dt, now, "therapist",
                                 "therapists", "therapist")

    def appointment_outcomes(self, from_dt=None, to_dt=None, now=None):
        start, end = self._period(from_dt, to_dt, now)
        with self.store.read() as conn:
            rows = conn.execute(
                "SELECT status, cancel_outcome, COUNT(*) AS n FROM "
                "appointments WHERE starts_at>=? AND starts_at<? "
                "GROUP BY status, cancel_outcome",
                (d.fmt_dt(start), d.fmt_dt(end))).fetchall()
            by_status = {}
            outcomes = {}
            total = 0
            for row in rows:
                by_status[row["status"]] = \
                    by_status.get(row["status"], 0) + row["n"]
                if row["cancel_outcome"]:
                    outcomes[row["cancel_outcome"]] = \
                        outcomes.get(row["cancel_outcome"], 0) + row["n"]
                total += row["n"]
            decided = by_status.get("completed", 0) + \
                by_status.get("no_show", 0)
            return {
                "from": d.fmt_dt(start), "to": d.fmt_dt(end),
                "total": total, "by_status": by_status,
                "cancel_outcomes": outcomes,
                "no_show_rate_bps": int(round(
                    by_status.get("no_show", 0) * 10000 / decided))
                if decided else 0,
                "no_show_denominator": decided,
            }

    def package_liability(self, now=None):
        now = self.svc._now(now)
        packages = []
        total_credits = 0
        total_value = 0
        for package in self.svc.list_packages():
            if package["status"] not in ("active", "frozen",
                                         "exhausted"):
                continue
            balance = package["balance"]
            if balance <= 0:
                continue
            # Value remaining credits at the package's per-credit
            # price (net), exact round-half-up.
            value = d.round_half_up_div(
                package["price_cents"] * balance,
                package["credits_total"]) \
                if package["credits_total"] else 0
            packages.append({
                "package_id": package["id"],
                "client_id": package["client_id"],
                "plan_name": package["plan_name"],
                "status": package["status"],
                "expires_on": package["expires_on"],
                "credits_remaining": balance,
                "value_cents": value})
            total_credits += balance
            total_value += value
        return {"as_of": d.fmt_dt(now),
                "credits_outstanding": total_credits,
                "value_cents": total_value, "packages": packages}

    def gift_card_liability(self, now=None):
        now = self.svc._now(now)
        # Expired cards still holding a balance are still money
        # owed (until swept); they must not vanish from liability.
        cards = [c for c in self.svc.list_gift_cards()
                 if c["status"] in ("active", "expired")
                 and c["balance_cents"] > 0]
        return {"as_of": d.fmt_dt(now),
                "active_cards": len(
                    [c for c in cards if c["status"] == "active"]),
                "liability_cents": sum(c["balance_cents"]
                                       for c in cards),
                "cards": [{"code": c["code"],
                           "balance_cents": c["balance_cents"],
                           "status": c["status"],
                           "expires_on": c["expires_on"]}
                          for c in cards]}

    def expiring(self, within_days=30, now=None):
        """Consents and certifications expiring soon (or expired)."""
        now = self.svc._now(now)
        d.require_int(within_days, "within_days", minimum=0,
                      maximum=3650)
        horizon = d.fmt_date((now + timedelta(days=within_days)).date())
        today = d.fmt_date(now.date())
        with self.store.read() as conn:
            consents = [dict(r) for r in conn.execute(
                "SELECT id AS client_id, name, consent_expires_on "
                "FROM clients WHERE status='active' AND "
                "consent_expires_on!='' AND consent_expires_on<=? "
                "ORDER BY consent_expires_on", (horizon,))]
            for row in consents:
                row["expired"] = row["consent_expires_on"] < today
            missing = [dict(r) for r in conn.execute(
                "SELECT id AS client_id, name FROM clients WHERE "
                "status='active' AND consent_signed_on='' "
                "ORDER BY name")]
            certs = [dict(r) for r in conn.execute(
                "SELECT c.therapist_id, t.name AS therapist_name, "
                "c.name AS certification, c.expires_on FROM "
                "therapist_certs c JOIN therapists t "
                "ON t.id=c.therapist_id WHERE c.expires_on!='' AND "
                "c.expires_on<=? ORDER BY c.expires_on", (horizon,))]
            for row in certs:
                row["expired"] = row["expires_on"] < today
            packages = [dict(r) for r in conn.execute(
                "SELECT id AS package_id, client_id, expires_on FROM "
                "client_packages WHERE status IN ('active','frozen') "
                "AND expires_on<=? ORDER BY expires_on", (horizon,))]
            cards = [dict(r) for r in conn.execute(
                "SELECT code, balance_cents, expires_on FROM "
                "gift_cards WHERE status='active' AND "
                "expires_on!='' AND expires_on<=? "
                "ORDER BY expires_on", (horizon,))]
            return {"as_of": d.fmt_dt(now), "within_days": within_days,
                    "consents_expiring": consents,
                    "consents_missing": missing,
                    "certifications_expiring": certs,
                    "packages_expiring": packages,
                    "gift_cards_expiring": cards}

    def retail(self, from_dt=None, to_dt=None, now=None):
        start, end = self._period(from_dt, to_dt, now)
        with self.store.read() as conn:
            rows = conn.execute(
                "SELECT l.description AS name, SUM(l.qty) AS qty, "
                "SUM(l.net_cents) AS net FROM invoice_lines l "
                "JOIN invoices i ON i.id=l.invoice_id WHERE "
                "i.kind='retail' AND i.status!='void' AND "
                "i.issued_at>=? AND i.issued_at<? "
                "GROUP BY l.description ORDER BY net DESC",
                (d.fmt_dt(start), d.fmt_dt(end))).fetchall()
            products = [self.svc._product_dict(r) for r in conn.execute(
                "SELECT * FROM products ORDER BY name")]
            return {"from": d.fmt_dt(start), "to": d.fmt_dt(end),
                    "sold": [{"name": r["name"], "qty": r["qty"],
                              "net_cents": r["net"] or 0}
                             for r in rows],
                    "net_cents": sum(r["net"] or 0 for r in rows),
                    "low_stock": [p for p in products
                                  if p["active"] and p["low_stock"]],
                    "stock_value_cents": sum(
                        p["stock"] * p["price_cents"] for p in products
                        if p["active"])}

    def payroll(self, from_dt=None, to_dt=None, now=None):
        """Therapist pay for completed treatments in the period:
        per-treatment fee plus revenue share of the service price.
        Rates are the snapshot taken at completion, so changing a
        therapist's rates never rewrites historical payroll
        (appointments completed before snapshots existed fall back
        to current rates). Couples treatments split the service
        price between the two therapists — an odd cent goes to
        therapist 1 — before applying each one's share; each still
        earns their full per-treatment fee."""
        start, end = self._period(from_dt, to_dt, now)
        with self.store.read() as conn:
            therapists = {r["id"]: dict(r) for r in conn.execute(
                "SELECT * FROM therapists")}
            rows = conn.execute(
                "SELECT * FROM appointments WHERE status='completed' "
                "AND starts_at>=? AND starts_at<? ORDER BY starts_at",
                (d.fmt_dt(start), d.fmt_dt(end))).fetchall()
            per_therapist = {}
            for appt in rows:
                ids = [appt["therapist_id"]]
                if appt["therapist2_id"]:
                    ids.append(appt["therapist2_id"])
                price = appt["service_price_cents"]
                if len(ids) == 2:
                    bases = [price - price // 2, price // 2]
                else:
                    bases = [price]
                snapshots = [
                    (appt["therapist_fee_cents"],
                     appt["therapist_share_bps"]),
                    (appt["therapist2_fee_cents"],
                     appt["therapist2_share_bps"])]
                for index, therapist_id in enumerate(ids):
                    therapist = therapists.get(therapist_id)
                    if therapist is None:
                        continue
                    entry = per_therapist.setdefault(therapist_id, {
                        "therapist_id": therapist_id,
                        "name": therapist["name"], "treatments": 0,
                        "fees_cents": 0, "share_cents": 0,
                        "total_cents": 0})
                    snap_fee, snap_share = snapshots[index]
                    fee = therapist["per_treatment_fee_cents"] \
                        if snap_fee is None else snap_fee
                    share_bps = therapist["revenue_share_bps"] \
                        if snap_share is None else snap_share
                    share = d.share_cents(bases[index], share_bps)
                    entry["treatments"] += 1
                    entry["fees_cents"] += fee
                    entry["share_cents"] += share
                    entry["total_cents"] += fee + share
            entries = sorted(per_therapist.values(),
                             key=lambda e: e["name"])
            return {"from": d.fmt_dt(start), "to": d.fmt_dt(end),
                    "therapists": entries,
                    "total_cents": sum(e["total_cents"]
                                       for e in entries)}

    def client_statement(self, client_id, now=None):
        now = self.svc._now(now)
        client = self.svc.get_client(client_id)
        invoices = self.svc.list_invoices(client_id=client_id)
        packages = self.svc.list_packages(client_id=client_id)
        appointments = self.svc.list_appointments(client_id=client_id)
        return {
            "as_of": d.fmt_dt(now), "client": client,
            "credit_balance": self.svc.client_credit_balance(
                client_id, now=now),
            "packages": packages,
            "invoices": invoices,
            "open_balance_cents": sum(
                i["balance_cents"] for i in invoices),
            "appointments": appointments,
        }
