"""Business logic for LawDesk Pro."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import domain as d
from .errors import ConflictError, NotFoundError, StateError, ValidationError


class LawDesk:
    def __init__(self, store):
        self.store = store

    # ---------- clients ----------
    def add_client(self, name, id_number="", phone="", email="",
                   address="", notes=""):
        name = d.clean_text(name, "name", required=True, max_len=200)
        id_number = d.clean_text(id_number, "id_number", max_len=30)
        values = (name, id_number, d.validate_phone(phone),
                  d.validate_email(email),
                  d.clean_text(address, "address", max_len=300),
                  d.clean_text(notes, "notes", max_len=2000))
        with self.store.transaction():
            if id_number:
                existing = self.store.query_one(
                    "SELECT id FROM clients WHERE id_number=?", (id_number,))
                if existing:
                    raise ConflictError(
                        f"client with id_number {id_number} already exists "
                        f"(#{existing['id']})")
            return self.store.insert(
                "INSERT INTO clients(name,id_number,phone,email,address,"
                "notes) VALUES(?,?,?,?,?,?)", values)

    def get_client(self, client_id):
        row = self.store.query_one("SELECT * FROM clients WHERE id=?",
                                   (client_id,))
        if not row:
            raise NotFoundError(f"client #{client_id} not found")
        return row

    def list_clients(self, search=""):
        search = d.clean_text(search, "search", max_len=200)
        if search:
            esc = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{esc}%"
            return self.store.query(
                "SELECT * FROM clients WHERE name LIKE ? ESCAPE '\\' OR id_number LIKE ? ESCAPE '\\' "
                "OR phone LIKE ? ESCAPE '\\' ORDER BY name", (like, like, like))
        return self.store.query("SELECT * FROM clients ORDER BY name")

    def conflict_check(self, name):
        """Warn if a prospective client matches an existing client or an
        opposing party in any matter (basic conflict-of-interest scan)."""
        target = d.normalize_name(d.clean_text(name, "name", required=True))
        hits = []
        for client in self.store.query("SELECT id,name FROM clients"):
            other = d.normalize_name(client["name"])
            if other != target and target and (target in other or other in target):
                hits.append({"type": "possible_existing_client",
                             "client_id": client["id"],
                             "name": client["name"]})
            if other == target:
                hits.append({"type": "existing_client", "client_id": client["id"],
                             "name": client["name"]})
        for matter in self.store.query(
                "SELECT id,title,opposing_party,status FROM matters "
                "WHERE opposing_party<>''"):
            other = d.normalize_name(matter["opposing_party"])
            if other != target and target and (target in other or other in target):
                hits.append({"type": "possible_opposing_party",
                             "matter_id": matter["id"],
                             "title": matter["title"],
                             "status": matter["status"],
                             "name": matter["opposing_party"]})
            if other == target:
                hits.append({"type": "opposing_party",
                             "matter_id": matter["id"],
                             "title": matter["title"],
                             "status": matter["status"],
                             "name": matter["opposing_party"]})
        return hits

    # ---------- matters ----------
    def add_matter(self, client_id, title, area="other", court="",
                   case_number="", opposing_party="", attorney="",
                   hourly_rate_cents=0, opened_on=None, notes=""):
        self.get_client(client_id)
        title = d.clean_text(title, "title", required=True, max_len=300)
        d.validate_choice(area, d.MATTER_AREAS, "area")
        if hourly_rate_cents:
            d.validate_cents(hourly_rate_cents, "hourly rate")
        opened = d.parse_date(opened_on, "opened_on") if opened_on else date.today()
        return self.store.insert(
            "INSERT INTO matters(client_id,title,area,court,case_number,"
            "opposing_party,attorney,hourly_rate_cents,opened_on,notes) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (client_id, title, area,
             d.clean_text(court, "court", max_len=200),
             d.clean_text(case_number, "case_number", max_len=100),
             d.clean_text(opposing_party, "opposing_party", max_len=200),
             d.clean_text(attorney, "attorney", max_len=200),
             hourly_rate_cents, opened.isoformat(),
             d.clean_text(notes, "notes", max_len=2000)))

    def get_matter(self, matter_id):
        row = self.store.query_one(
            "SELECT m.*, c.name AS client_name FROM matters m "
            "JOIN clients c ON c.id=m.client_id WHERE m.id=?", (matter_id,))
        if not row:
            raise NotFoundError(f"matter #{matter_id} not found")
        return row

    def list_matters(self, status=None, client_id=None):
        sql = ("SELECT m.*, c.name AS client_name FROM matters m "
               "JOIN clients c ON c.id=m.client_id WHERE 1=1")
        params = []
        if status:
            d.validate_choice(status, d.MATTER_STATUSES, "status")
            sql += " AND m.status=?"
            params.append(status)
        if client_id:
            sql += " AND m.client_id=?"
            params.append(client_id)
        return self.store.query(sql + " ORDER BY m.id DESC", params)

    def set_matter_status(self, matter_id, status, on=None):
        matter = self.get_matter(matter_id)
        d.validate_choice(status, d.MATTER_STATUSES, "status")
        allowed = {"open": {"open", "active", "on_hold", "closed"},
                   "active": {"active", "on_hold", "closed"},
                   "on_hold": {"on_hold", "active", "closed"},
                   "closed": {"closed", "active", "archived"},
                   "archived": {"archived"}}
        if status not in allowed[matter["status"]]:
            raise StateError(
                f"matter cannot move from {matter['status']} to {status}")
        if status in ("closed", "archived"):
            pending = self.store.query_one(
                "SELECT COUNT(*) AS n FROM deadlines WHERE matter_id=? "
                "AND status='pending'", (matter_id,))["n"]
            if pending and status == "archived":
                raise StateError(
                    f"matter has {pending} pending deadlines; "
                    "complete or cancel them before archiving")
            closed_on = (d.parse_date(on, "closed_on") if on
                         else date.today()).isoformat()
        else:
            closed_on = None
        with self.store.transaction() as conn:
            conn.execute("UPDATE matters SET status=?, closed_on=? WHERE id=?",
                         (status, closed_on, matter_id))
        return self.get_matter(matter_id)

    # ---------- deadlines ----------
    def add_deadline(self, matter_id, title, due_at, kind="other",
                     duration_minutes=60, priority="normal", notes=""):
        matter = self.get_matter(matter_id)
        if matter["status"] in ("closed", "archived"):
            raise StateError("cannot add a deadline to a closed matter")
        title = d.clean_text(title, "title", required=True, max_len=300)
        d.validate_choice(kind, d.DEADLINE_KINDS, "kind")
        d.validate_choice(priority, d.PRIORITIES, "priority")
        if isinstance(duration_minutes, bool) \
                or not isinstance(duration_minutes, int) \
                or not 1 <= duration_minutes <= 60 * 24:
            raise ValidationError("duration_minutes must be 1..1440")
        due = d.parse_datetime(due_at, "due_at")
        with self.store.transaction():
            if kind == "hearing":
                self._check_hearing_conflict(matter["attorney"], due,
                                             duration_minutes)
            return self._insert_deadline(matter_id, title, due, kind,
                                         duration_minutes, priority, notes)

    def _insert_deadline(self, matter_id, title, due, kind,
                         duration_minutes, priority, notes):
        return self.store.insert(
            "INSERT INTO deadlines(matter_id,kind,title,due_at,"
            "duration_minutes,priority,notes) VALUES(?,?,?,?,?,?,?)",
            (matter_id, kind, title, due.isoformat(timespec="minutes"),
             duration_minutes, priority,
             d.clean_text(notes, "notes", max_len=2000)))

    def _check_hearing_conflict(self, attorney, start, duration_minutes,
                                exclude_id=None):
        end = start + timedelta(minutes=duration_minutes)
        rows = self.store.query(
            "SELECT dl.id, dl.title, dl.due_at, dl.duration_minutes, "
            "m.attorney FROM deadlines dl JOIN matters m ON m.id=dl.matter_id "
            "WHERE dl.kind='hearing' AND dl.status='pending'")
        for row in rows:
            if row["id"] == exclude_id:
                continue
            if d.normalize_name(row["attorney"]) != d.normalize_name(attorney):
                continue
            other_start = datetime.fromisoformat(row["due_at"])
            other_end = other_start + timedelta(
                minutes=row["duration_minutes"])
            if start < other_end and other_start < end:
                raise ConflictError(
                    f"hearing conflict for {attorney}: overlaps "
                    f"'{row['title']}' at {row['due_at']}")

    def set_deadline_status(self, deadline_id, status):
        d.validate_choice(status, d.DEADLINE_STATUSES, "status")
        with self.store.transaction() as conn:
            row = self.store.query_one("SELECT * FROM deadlines WHERE id=?",
                                       (deadline_id,))
            if not row:
                raise NotFoundError(f"deadline #{deadline_id} not found")
            if status == "pending" and row["status"] != "pending":
                matter = self.get_matter(row["matter_id"])
                if matter["status"] == "archived":
                    raise StateError(
                        "cannot reopen a deadline on an archived matter")
                if row["kind"] == "hearing":
                    self._check_hearing_conflict(
                        matter["attorney"],
                        datetime.fromisoformat(row["due_at"]),
                        row["duration_minutes"], exclude_id=deadline_id)
            conn.execute("UPDATE deadlines SET status=? WHERE id=?",
                         (status, deadline_id))
        return self.store.query_one("SELECT * FROM deadlines WHERE id=?",
                                    (deadline_id,))

    def upcoming_deadlines(self, days=7, today=None):
        if isinstance(days, bool) or not isinstance(days, int) \
                or not 0 <= days <= 3650:
            raise ValidationError("days must be 0..3650")
        today = d.parse_date(today, "today") if today else date.today()
        start = datetime.combine(today, datetime.min.time())
        end = start + timedelta(days=max(days, 0))
        return self.store.query(
            "SELECT dl.*, m.title AS matter_title, c.name AS client_name "
            "FROM deadlines dl JOIN matters m ON m.id=dl.matter_id "
            "JOIN clients c ON c.id=m.client_id "
            "WHERE dl.status='pending' AND dl.due_at>=? AND dl.due_at<? "
            "ORDER BY dl.due_at",
            (start.isoformat(timespec="minutes"),
             end.isoformat(timespec="minutes")))

    def overdue_deadlines(self, now=None):
        now = d.parse_datetime(now, "now") if now else datetime.now()
        return self.store.query(
            "SELECT dl.*, m.title AS matter_title, c.name AS client_name "
            "FROM deadlines dl JOIN matters m ON m.id=dl.matter_id "
            "JOIN clients c ON c.id=m.client_id "
            "WHERE dl.status='pending' AND dl.due_at<? ORDER BY dl.due_at",
            (now.isoformat(timespec="minutes"),))

    # ---------- time & billing ----------
    def log_time(self, matter_id, minutes, description="", worked_on=None,
                 billable=True):
        matter = self.get_matter(matter_id)
        if matter["status"] == "archived":
            raise StateError("cannot log time on an archived matter")
        d.time_charge_cents(minutes, matter["hourly_rate_cents"] or 1)
        worked = d.parse_date(worked_on, "worked_on") if worked_on \
            else date.today()
        return self.store.insert(
            "INSERT INTO time_entries(matter_id,worked_on,minutes,"
            "description,billable) VALUES(?,?,?,?,?)",
            (matter_id, worked.isoformat(), minutes,
             d.clean_text(description, "description", max_len=500),
             1 if billable else 0))

    def unbilled_time(self, matter_id):
        matter = self.get_matter(matter_id)
        rows = self.store.query(
            "SELECT * FROM time_entries WHERE matter_id=? AND billable=1 "
            "AND billed_charge_id IS NULL ORDER BY worked_on", (matter_id,))
        minutes = sum(r["minutes"] for r in rows)
        amount = sum(d.time_charge_cents(r["minutes"],
                                         matter["hourly_rate_cents"])
                     for r in rows) if matter["hourly_rate_cents"] else 0
        return {"entries": rows, "minutes": minutes, "amount_cents": amount}

    def bill_time(self, matter_id, issued_on=None, due_days=30,
                  vat_rate=d.VAT_RATE_PERCENT):
        """Turn all unbilled billable time into one charge (net + VAT)."""
        with self.store.transaction():
            return self._bill_time_locked(matter_id, issued_on, due_days,
                                          vat_rate)

    def _bill_time_locked(self, matter_id, issued_on, due_days, vat_rate):
        matter = self.get_matter(matter_id)
        if matter["status"] == "archived":
            raise StateError("cannot bill an archived matter")
        if not matter["hourly_rate_cents"]:
            raise StateError("matter has no hourly rate set")
        pending = self.unbilled_time(matter_id)
        if not pending["entries"]:
            raise StateError("no unbilled time on this matter")
        if isinstance(due_days, bool) or not isinstance(due_days, int) \
                or not 0 <= due_days <= 365:
            raise ValidationError("due_days must be 0..365")
        issued = d.parse_date(issued_on, "issued_on") if issued_on \
            else date.today()
        net = pending["amount_cents"]
        vat = d.vat_on(net, vat_rate)
        hours = pending["minutes"] / 60
        description = f"Legal services: {hours:.2f} hours"
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO charges(matter_id,kind,description,net_cents,"
                "vat_cents,issued_on,due_on) VALUES(?,?,?,?,?,?,?)",
                (matter_id, "fee", description, net, vat,
                 issued.isoformat(),
                 (issued + timedelta(days=due_days)).isoformat()))
            charge_id = cur.lastrowid
            conn.executemany(
                "UPDATE time_entries SET billed_charge_id=? WHERE id=?",
                [(charge_id, e["id"]) for e in pending["entries"]])
        return self.get_charge(charge_id)

    def add_charge(self, matter_id, net_cents, kind="fee", description="",
                   issued_on=None, due_days=30, vat_rate=None):
        matter = self.get_matter(matter_id)
        if matter["status"] == "archived":
            raise StateError("cannot charge an archived matter")
        if vat_rate is None:
            vat_rate = 0 if kind == "court_fee" else d.VAT_RATE_PERCENT
        d.validate_choice(kind, d.CHARGE_KINDS, "kind")
        d.validate_cents(net_cents, "net amount")
        if isinstance(due_days, bool) or not isinstance(due_days, int) \
                or not 0 <= due_days <= 365:
            raise ValidationError("due_days must be 0..365")
        issued = d.parse_date(issued_on, "issued_on") if issued_on \
            else date.today()
        charge_id = self.store.insert(
            "INSERT INTO charges(matter_id,kind,description,net_cents,"
            "vat_cents,issued_on,due_on) VALUES(?,?,?,?,?,?,?)",
            (matter_id, kind,
             d.clean_text(description, "description", max_len=500),
             net_cents, d.vat_on(net_cents, vat_rate), issued.isoformat(),
             (issued + timedelta(days=due_days)).isoformat()))
        return self.get_charge(charge_id)

    def get_charge(self, charge_id):
        row = self.store.query_one("SELECT * FROM charges WHERE id=?",
                                   (charge_id,))
        if not row:
            raise NotFoundError(f"charge #{charge_id} not found")
        row["total_cents"] = row["net_cents"] + row["vat_cents"]
        return row

    def void_charge(self, charge_id, force=False):
        with self.store.transaction():
            return self._void_charge_locked(charge_id, force)

    def _void_charge_locked(self, charge_id, force):
        charge = self.get_charge(charge_id)
        if charge["voided"]:
            raise StateError("charge already voided")
        paid = self.matter_balance(charge["matter_id"])["paid_cents"]
        if paid and not force:
            raise StateError(
                "matter already has payments; voiding would create a "
                "credit balance (pass force=True to confirm)")
        with self.store.transaction() as conn:
            conn.execute("UPDATE charges SET voided=1 WHERE id=?",
                         (charge_id,))
            conn.execute(
                "UPDATE time_entries SET billed_charge_id=NULL "
                "WHERE billed_charge_id=?", (charge_id,))
        return self.get_charge(charge_id)

    def add_payment(self, matter_id, amount_cents, method="bank_transfer",
                    paid_on=None, reference=""):
        matter = self.get_matter(matter_id)
        if matter["status"] == "archived":
            raise StateError("cannot record payment on an archived matter")
        d.validate_choice(method, d.PAYMENT_METHODS, "method")
        d.validate_cents(amount_cents, "amount")
        paid = d.parse_date(paid_on, "paid_on") if paid_on else date.today()
        return self.store.insert(
            "INSERT INTO payments(matter_id,amount_cents,method,paid_on,"
            "reference) VALUES(?,?,?,?,?)",
            (matter_id, amount_cents, method, paid.isoformat(),
             d.clean_text(reference, "reference", max_len=200)))

    def matter_balance(self, matter_id):
        self.get_matter(matter_id)
        charged = self.store.query_one(
            "SELECT COALESCE(SUM(net_cents+vat_cents),0) AS total "
            "FROM charges WHERE matter_id=? AND voided=0",
            (matter_id,))["total"]
        paid = self.store.query_one(
            "SELECT COALESCE(SUM(amount_cents),0) AS total FROM payments "
            "WHERE matter_id=?", (matter_id,))["total"]
        return {"charged_cents": charged, "paid_cents": paid,
                "balance_cents": charged - paid}

    def arrears(self, today=None):
        today = d.parse_date(today, "today") if today else date.today()
        rows = []
        for matter in self.list_matters():
            balance = self.matter_balance(matter["id"])
            if balance["balance_cents"] > 0:
                overdue = self.store.query_one(
                    "SELECT COUNT(*) AS n FROM charges WHERE matter_id=? "
                    "AND voided=0 AND due_on IS NOT NULL AND due_on<?",
                    (matter["id"], today.isoformat()))["n"]
                overdue_total = self.store.query_one(
                    "SELECT COALESCE(SUM(net_cents+vat_cents),0) AS t "
                    "FROM charges WHERE matter_id=? AND voided=0 "
                    "AND due_on IS NOT NULL AND due_on<?",
                    (matter["id"], today.isoformat()))["t"]
                overdue_cents = max(0, min(balance["balance_cents"],
                                           overdue_total
                                           - balance["paid_cents"]))
                rows.append({**matter, **balance,
                             "overdue_charges": overdue,
                             "overdue_cents": overdue_cents})
        return sorted(rows, key=lambda r: -r["balance_cents"])

    # ---------- trust account ----------
    def trust_balance(self, client_id):
        self.get_client(client_id)
        row = self.store.query_one(
            "SELECT COALESCE(SUM(CASE WHEN kind='deposit' THEN amount_cents "
            "ELSE -amount_cents END),0) AS balance FROM trust_entries "
            "WHERE client_id=?", (client_id,))
        return row["balance"]

    def add_trust_entry(self, client_id, kind, amount_cents, matter_id=None,
                        entry_on=None, reference=""):
        self.get_client(client_id)
        if matter_id:
            matter = self.get_matter(matter_id)
            if matter["client_id"] != client_id:
                raise ValidationError("matter belongs to a different client")
        d.validate_choice(kind, d.TRUST_KINDS, "kind")
        d.validate_cents(amount_cents, "amount")
        if kind == "fee_transfer" and not matter_id:
            raise ValidationError(
                "fee_transfer requires a matter so the payment is recorded")
        if kind == "fee_transfer" and matter_id \
                and self.get_matter(matter_id)["status"] == "archived":
            raise StateError("cannot transfer fees on an archived matter")
        entry_date = d.parse_date(entry_on, "entry_on") if entry_on \
            else date.today()
        reference = d.clean_text(reference, "reference", max_len=200)
        with self.store.transaction():
            if kind != "deposit":
                if amount_cents > self.trust_balance(client_id):
                    raise StateError(
                        "insufficient trust balance for this client")
                if matter_id:
                    matter_balance = self.store.query_one(
                        "SELECT COALESCE(SUM(CASE WHEN kind='deposit' "
                        "THEN amount_cents ELSE -amount_cents END),0) AS b "
                        "FROM trust_entries WHERE matter_id=?",
                        (matter_id,))["b"]
                    unallocated = self.store.query_one(
                        "SELECT COALESCE(SUM(CASE WHEN kind='deposit' "
                        "THEN amount_cents ELSE -amount_cents END),0) AS b "
                        "FROM trust_entries WHERE client_id=? "
                        "AND matter_id IS NULL", (client_id,))["b"]
                    if amount_cents > matter_balance + max(unallocated, 0):
                        raise StateError(
                            "insufficient trust balance for this matter")
                # backdating must not make the running balance negative
                rows = self.store.query(
                    "SELECT kind, amount_cents, entry_on FROM trust_entries "
                    "WHERE client_id=? ORDER BY entry_on, id", (client_id,))
                rows.append({"kind": kind, "amount_cents": amount_cents,
                             "entry_on": entry_date.isoformat()})
                rows.sort(key=lambda r: r["entry_on"])
                running = 0
                for row in rows:
                    running += row["amount_cents"] \
                        if row["kind"] == "deposit" else -row["amount_cents"]
                    if running < 0:
                        raise StateError(
                            "entry would make the trust balance negative "
                            "on its date")
                if matter_id:
                    mrows = self.store.query(
                        "SELECT kind, amount_cents, entry_on, matter_id "
                        "FROM trust_entries WHERE client_id=? "
                        "ORDER BY entry_on, id", (client_id,))
                    mrows.append({"kind": kind,
                                  "amount_cents": amount_cents,
                                  "entry_on": entry_date.isoformat(),
                                  "matter_id": matter_id})
                    mrows.sort(key=lambda r: r["entry_on"])
                    mrun = 0
                    for row in mrows:
                        if row["matter_id"] == matter_id:
                            mrun += row["amount_cents"] \
                                if row["kind"] == "deposit" \
                                else -row["amount_cents"]
                        elif row["matter_id"] is None:
                            mrun += row["amount_cents"] \
                                if row["kind"] == "deposit" \
                                else -row["amount_cents"]
                        if mrun < 0:
                            raise StateError(
                                "entry would make the matter trust "
                                "balance negative on its date")
            entry_id = self.store.insert(
                "INSERT INTO trust_entries(client_id,matter_id,kind,"
                "amount_cents,entry_on,reference) VALUES(?,?,?,?,?,?)",
                (client_id, matter_id, kind, amount_cents,
                 entry_date.isoformat(), reference))
            if kind == "fee_transfer" and matter_id:
                # money moved from trust to fees is a payment on the matter
                self.store.insert(
                    "INSERT INTO payments(matter_id,amount_cents,method,"
                    "paid_on,reference) VALUES(?,?,?,?,?)",
                    (matter_id, amount_cents, "bank_transfer",
                     entry_date.isoformat(),
                     reference or f"trust transfer #{entry_id}"))
            return entry_id

    def trust_statement(self, client_id):
        self.get_client(client_id)
        rows = self.store.query(
            "SELECT * FROM trust_entries WHERE client_id=? "
            "ORDER BY entry_on, id", (client_id,))
        running = 0
        for row in rows:
            running += row["amount_cents"] if row["kind"] == "deposit" \
                else -row["amount_cents"]
            row["running_balance_cents"] = running
        return rows

    # ---------- dashboard ----------
    def dashboard(self, today=None):
        today = d.parse_date(today, "today") if today else date.today()
        counts = {row["status"]: row["n"] for row in self.store.query(
            "SELECT status, COUNT(*) AS n FROM matters GROUP BY status")}
        arrears_rows = self.arrears(today)
        unbilled_minutes = self.store.query_one(
            "SELECT COALESCE(SUM(minutes),0) AS m FROM time_entries "
            "WHERE billable=1 AND billed_charge_id IS NULL")["m"]
        trust_total = self.store.query_one(
            "SELECT COALESCE(SUM(CASE WHEN kind='deposit' THEN amount_cents "
            "ELSE -amount_cents END),0) AS total FROM trust_entries")["total"]
        return {
            "clients": self.store.query_one(
                "SELECT COUNT(*) AS n FROM clients")["n"],
            "matters_by_status": counts,
            "open_matters": sum(counts.get(s, 0)
                                for s in ("open", "active", "on_hold")),
            "overdue_deadlines": len(self.overdue_deadlines(
                datetime.now() if today == date.today()
                else datetime.combine(today, datetime.min.time()))),
            "deadlines_next_7_days": len(self.upcoming_deadlines(7, today)),
            "arrears_cents": sum(r["balance_cents"] for r in arrears_rows),
            "arrears_matters": len(arrears_rows),
            "unbilled_minutes": unbilled_minutes,
            "trust_total_cents": trust_total,
        }
