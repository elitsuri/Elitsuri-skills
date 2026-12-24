#!/usr/bin/env python3
"""FollowUpDesk Pro — local Hebrew RTL lead & quote follow-up system.

Python stdlib only. Data stays in a local SQLite file. No network calls.
Run: python3 app.py [--port 8765] [--db followupdesk.db] [--no-seed]
"""
import argparse, csv, html, io, json, math, os, re, sqlite3, sys, threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

STAGES = {
    "new": "ליד חדש", "talked": "דיברנו", "quote_sent": "הצעה נשלחה",
    "won": "נסגר ✓", "lost": "אבוד",
}
OPEN_STAGES = ("new", "talked", "quote_sent")
APP_VERSION = "2.0.0"

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, business TEXT DEFAULT '',
  email TEXT DEFAULT '', phone TEXT DEFAULT '', notes TEXT DEFAULT '',
  created_at TEXT DEFAULT (date('now')));
CREATE TABLE IF NOT EXISTS opportunities(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  title TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'new',
  next_action TEXT DEFAULT '', next_date TEXT DEFAULT '',
  quote_amount REAL, quote_sent_date TEXT DEFAULT '', currency TEXT DEFAULT '₪',
  created_at TEXT DEFAULT (date('now')), updated_at TEXT DEFAULT (date('now')));
CREATE TABLE IF NOT EXISTS activities(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  opportunity_id INTEGER, kind TEXT DEFAULT 'note', text TEXT NOT NULL,
  created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    def __init__(self, path):
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        for table, col, ddl in [
            ("clients", "tags", "ALTER TABLE clients ADD COLUMN tags TEXT DEFAULT ''"),
            ("opportunities", "lost_reason", "ALTER TABLE opportunities ADD COLUMN lost_reason TEXT DEFAULT ''"),
            ("opportunities", "closed_date", "ALTER TABLE opportunities ADD COLUMN closed_date TEXT DEFAULT ''"),
        ]:
            cols = [r[1] for r in self.db.execute(f"PRAGMA table_info({table})")]
            if col not in cols:
                self.db.execute(ddl)
        self.db.commit()

    # ---------- clients ----------
    def add_client(self, name, business="", email="", phone="", notes="", tags=""):
        name = (name or "").strip()
        if not name:
            raise ValueError("חובה למלא שם לקוח")
        if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email.strip()):
            raise ValueError("כתובת האימייל לא תקינה")
        cur = self.db.execute(
            "INSERT INTO clients(name,business,email,phone,notes,tags) VALUES(?,?,?,?,?,?)",
            (name, business.strip(), email.strip(), phone.strip(), notes.strip(), tags.strip()))
        self.db.commit()
        cid = cur.lastrowid
        self.log(cid, None, "created", "הלקוח נוצר")
        return cid

    def update_client(self, cid, name, business="", email="", phone="", notes="", tags=""):
        if not (name or "").strip():
            raise ValueError("חובה למלא שם לקוח")
        if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email.strip()):
            raise ValueError("כתובת האימייל לא תקינה")
        self.db.execute("UPDATE clients SET name=?,business=?,email=?,phone=?,notes=?,tags=? WHERE id=?",
                        (name.strip(), business.strip(), email.strip(), phone.strip(), notes.strip(), tags.strip(), cid))
        self.db.commit()
        self.log(cid, None, "updated", "פרטי הלקוח עודכנו")

    def delete_client(self, cid):
        self.db.execute("DELETE FROM clients WHERE id=?", (cid,))
        self.db.commit()

    def get_client(self, cid):
        return self.db.execute("SELECT * FROM clients WHERE id=?", (cid,)).fetchone()

    def list_clients(self, q="", stage="", filt="", tag=""):
        rows = self.db.execute("SELECT * FROM clients ORDER BY name").fetchall()
        out = []
        today = date.today().isoformat()
        for c in rows:
            opps = self.opps_for(c["id"])
            if q and q not in c["name"] and q not in (c["business"] or ""):
                continue
            if stage and not any(o["stage"] == stage for o in opps):
                continue
            if filt == "overdue" and not any(
                    o["stage"] in OPEN_STAGES and o["next_date"] and o["next_date"] < today for o in opps):
                continue
            if filt == "open" and not any(o["stage"] in OPEN_STAGES for o in opps):
                continue
            if tag and tag not in [x.strip() for x in (c["tags"] or "").split(",")]:
                continue
            out.append((c, opps))
        return out

    # ---------- opportunities ----------
    def add_opp(self, client_id, title, stage="new", next_action="", next_date="",
                quote_amount=None, quote_sent_date=""):
        title = (title or "").strip()
        if not title:
            raise ValueError("חובה למלא כותרת להזדמנות")
        if stage not in STAGES:
            raise ValueError("שלב לא תקין")
        amount = self._amount(quote_amount)
        self._date(next_date, "תאריך הפעולה הבאה")
        self._date(quote_sent_date, "תאריך שליחת ההצעה")
        if stage == "quote_sent" and not quote_sent_date:
            quote_sent_date = date.today().isoformat()
        cur = self.db.execute(
            "INSERT INTO opportunities(client_id,title,stage,next_action,next_date,quote_amount,quote_sent_date)"
            " VALUES(?,?,?,?,?,?,?)",
            (client_id, title, stage, next_action.strip(), next_date, amount, quote_sent_date))
        self.db.commit()
        oid = cur.lastrowid
        self.log(client_id, oid, "created", f"נוצרה הזדמנות: {title} ({STAGES[stage]})")
        return oid

    def update_opp(self, oid, title, stage, next_action="", next_date="",
                   quote_amount=None, quote_sent_date="", lost_reason=None):
        row = self.get_opp(oid)
        if row is None:
            raise ValueError("ההזדמנות לא נמצאה")
        if not (title or "").strip():
            raise ValueError("חובה למלא כותרת להזדמנות")
        if stage not in STAGES:
            raise ValueError("שלב לא תקין")
        amount = self._amount(quote_amount)
        self._date(next_date, "תאריך הפעולה הבאה")
        self._date(quote_sent_date, "תאריך שליחת ההצעה")
        if stage == "quote_sent" and row["stage"] != "quote_sent" and not quote_sent_date:
            quote_sent_date = date.today().isoformat()
        self.db.execute(
            "UPDATE opportunities SET title=?,stage=?,next_action=?,next_date=?,quote_amount=?,"
            "quote_sent_date=?,updated_at=date('now') WHERE id=?",
            (title.strip(), stage, next_action.strip(), next_date, amount, quote_sent_date, oid))
        self.db.commit()
        if lost_reason is not None:
            self.db.execute("UPDATE opportunities SET lost_reason=? WHERE id=?", (lost_reason.strip(), oid))
            if stage in ("won","lost") and not row["closed_date"]:
                self.db.execute("UPDATE opportunities SET closed_date=date('now') WHERE id=?", (oid,))
            self.db.commit()
        if row["stage"] != stage:
            self.log(row["client_id"], oid, "stage",
                     f"השלב השתנה: {STAGES[row['stage']]} ← {STAGES[stage]} ({title.strip()})")
        else:
            self.log(row["client_id"], oid, "updated", f"ההזדמנות עודכנה: {title.strip()}")

    def set_stage(self, oid, stage):
        row = self.get_opp(oid)
        if row is None or stage not in STAGES:
            raise ValueError("שלב לא תקין")
        qsd = row["quote_sent_date"]
        if stage == "quote_sent" and not qsd:
            qsd = date.today().isoformat()
        closed = date.today().isoformat() if stage in ("won", "lost") else row["closed_date"]
        self.db.execute("UPDATE opportunities SET stage=?,quote_sent_date=?,closed_date=?,updated_at=date('now') WHERE id=?",
                        (stage, qsd, closed, oid))
        self.db.commit()
        self.log(row["client_id"], oid, "stage",
                 f"השלב השתנה: {STAGES[row['stage']]} ← {STAGES[stage]} ({row['title']})")

    def snooze(self, oid, days):
        row = self.get_opp(oid)
        if row is None:
            raise ValueError("ההזדמנות לא נמצאה")
        base = date.today()
        if row["next_date"]:
            try:
                base = max(base, date.fromisoformat(row["next_date"]))
            except ValueError:
                pass
        new_date = (base + timedelta(days=int(days))).isoformat()
        self.db.execute("UPDATE opportunities SET next_date=?,updated_at=date('now') WHERE id=?",
                        (new_date, oid))
        self.db.commit()
        self.log(row["client_id"], oid, "snooze", f"הפעולה נדחתה ל־{new_date} ({row['title']})")
        return new_date

    def delete_opp(self, oid):
        row = self.get_opp(oid)
        self.db.execute("DELETE FROM opportunities WHERE id=?", (oid,))
        self.db.commit()
        if row:
            self.log(row["client_id"], None, "deleted", f"ההזדמנות נמחקה: {row['title']}")

    def get_opp(self, oid):
        return self.db.execute("SELECT * FROM opportunities WHERE id=?", (oid,)).fetchone()

    def opps_for(self, client_id):
        return self.db.execute(
            "SELECT * FROM opportunities WHERE client_id=? ORDER BY next_date='', next_date, id",
            (client_id,)).fetchall()

    # ---------- activities ----------
    def log(self, client_id, opp_id, kind, text):
        self.db.execute("INSERT INTO activities(client_id,opportunity_id,kind,text) VALUES(?,?,?,?)",
                        (client_id, opp_id, kind, text))
        self.db.commit()

    def activities_for(self, client_id):
        return self.db.execute(
            "SELECT * FROM activities WHERE client_id=? ORDER BY id DESC", (client_id,)).fetchall()

    # ---------- dashboard ----------
    def dashboard(self, today=None):
        today = today or date.today()
        rows = self.db.execute(
            "SELECT o.*, c.name AS client_name FROM opportunities o JOIN clients c ON c.id=o.client_id"
            " WHERE o.stage IN ('new','talked','quote_sent') AND o.next_date<>''"
            " ORDER BY o.next_date").fetchall()
        overdue, due_today, upcoming = [], [], []
        for r in rows:
            try:
                d = date.fromisoformat(r["next_date"])
            except ValueError:
                continue
            (overdue if d < today else due_today if d == today else upcoming).append(r)
        pipeline = self.db.execute(
            "SELECT COALESCE(SUM(quote_amount),0) s, COUNT(*) n FROM opportunities"
            " WHERE stage IN ('new','talked','quote_sent') AND quote_amount IS NOT NULL").fetchone()
        won = self.db.execute("SELECT COUNT(*) n, COALESCE(SUM(quote_amount),0) s FROM opportunities WHERE stage='won'").fetchone()
        lost = self.db.execute("SELECT COUNT(*) n FROM opportunities WHERE stage='lost'").fetchone()
        closed = won["n"] + lost["n"]
        return {
            "overdue": overdue, "today": due_today, "upcoming": upcoming[:10],
            "pipeline_value": pipeline["s"], "pipeline_count": pipeline["n"],
            "won_count": won["n"], "won_value": won["s"], "lost_count": lost["n"],
            "win_rate": round(100 * won["n"] / closed) if closed else None,
            "clients": self.db.execute("SELECT COUNT(*) n FROM clients").fetchone()["n"],
            "last_backup": self.meta_get("last_backup", ""),
        }

    # ---------- CSV ----------
    CSV_FIELDS = ["client_name", "business", "email", "phone", "notes", "opp_title",
                  "stage", "next_action", "next_date", "quote_amount", "quote_sent_date"]

    def export_csv(self):
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=self.CSV_FIELDS)
        w.writeheader()
        rows = self.db.execute(
            "SELECT c.name client_name,c.business,c.email,c.phone,c.notes,o.title opp_title,"
            "o.stage,o.next_action,o.next_date,o.quote_amount,o.quote_sent_date"
            " FROM clients c LEFT JOIN opportunities o ON o.client_id=c.id ORDER BY c.name,o.id").fetchall()
        for r in rows:
            w.writerow({k: _csv_safe(r[k]) for k in self.CSV_FIELDS})
        return "﻿" + buf.getvalue()  # BOM so Excel shows Hebrew correctly

    def import_csv(self, text):
        text = text.lstrip("﻿")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or "client_name" not in reader.fieldnames:
            raise ValueError("קובץ ה־CSV חייב לכלול עמודת client_name")
        added_clients = added_opps = skipped = 0
        cache = {c["name"]: c["id"] for c in self.db.execute("SELECT id,name FROM clients")}
        for row in reader:
            name = (row.get("client_name") or "").strip()
            if not name:
                skipped += 1
                continue
            if name not in cache:
                cache[name] = self.add_client(name, row.get("business") or "", row.get("email") or "",
                                              row.get("phone") or "", row.get("notes") or "")
                added_clients += 1
            title = (row.get("opp_title") or "").strip()
            if title:
                stage = (row.get("stage") or "new").strip()
                if stage not in STAGES:
                    stage = "new"
                try:
                    self.add_opp(cache[name], title, stage, row.get("next_action") or "",
                                 (row.get("next_date") or "").strip(),
                                 row.get("quote_amount") or None,
                                 (row.get("quote_sent_date") or "").strip())
                    added_opps += 1
                except ValueError:
                    skipped += 1
        return {"clients": added_clients, "opportunities": added_opps, "skipped": skipped}

    # ---------- backup / restore ----------
    def backup_json(self):
        data = {"app": "FollowUpDesk Pro", "version": APP_VERSION,
                "exported_at": date.today().isoformat(),
                "clients": [dict(r) for r in self.db.execute("SELECT * FROM clients ORDER BY id")],
                "opportunities": [dict(r) for r in self.db.execute("SELECT * FROM opportunities ORDER BY id")],
                "activities": [dict(r) for r in self.db.execute("SELECT * FROM activities ORDER BY id")]}
        self.meta_set("last_backup", date.today().isoformat())
        return json.dumps(data, ensure_ascii=False, indent=1)

    def restore_json(self, text):
        try:
            data = json.loads(text)
        except Exception:
            raise ValueError("הקובץ אינו גיבוי תקין (JSON פגום)")
        if not isinstance(data, dict) or data.get("app") != "FollowUpDesk Pro" \
                or not isinstance(data.get("clients"), list) \
                or not isinstance(data.get("opportunities"), list):
            raise ValueError("הקובץ אינו גיבוי של FollowUpDesk Pro")
        client_ids = {c.get("id") for c in data["clients"]}
        for o in data["opportunities"]:
            if o.get("client_id") not in client_ids or o.get("stage") not in STAGES:
                raise ValueError("הגיבוי פגום: הזדמנות בלי לקוח תקין")
        with self.db:
            self.db.execute("DELETE FROM activities")
            self.db.execute("DELETE FROM opportunities")
            self.db.execute("DELETE FROM clients")
            for c in data["clients"]:
                self.db.execute("INSERT INTO clients(id,name,business,email,phone,notes,created_at,tags)"
                                " VALUES(?,?,?,?,?,?,?,?)",
                                (c["id"], c["name"], c.get("business", ""), c.get("email", ""),
                                 c.get("phone", ""), c.get("notes", ""), c.get("created_at", ""), c.get("tags", "")))
            for o in data["opportunities"]:
                self.db.execute("INSERT INTO opportunities(id,client_id,title,stage,next_action,next_date,"
                                "quote_amount,quote_sent_date,currency,created_at,updated_at)"
                                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                (o["id"], o["client_id"], o["title"], o["stage"], o.get("next_action", ""),
                                 o.get("next_date", ""), o.get("quote_amount"), o.get("quote_sent_date", ""),
                                 o.get("currency", "₪"), o.get("created_at", ""), o.get("updated_at", "")))
            for a in data.get("activities", []):
                if a.get("client_id") in client_ids:
                    self.db.execute("INSERT INTO activities(id,client_id,opportunity_id,kind,text,created_at)"
                                    " VALUES(?,?,?,?,?,?)",
                                    (a["id"], a["client_id"], a.get("opportunity_id"), a.get("kind", "note"),
                                     a["text"], a.get("created_at", "")))
        return {"clients": len(data["clients"]), "opportunities": len(data["opportunities"])}

    def meta_get(self, key, default=""):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def meta_set(self, key, value):
        self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=?",
                        (key, value, value))
        self.db.commit()

    @staticmethod
    def _amount(v):
        if v is None or v == "":
            return None
        try:
            a = float(str(v).replace(",", ""))
        except ValueError:
            raise ValueError("סכום ההצעה חייב להיות מספר")
        if a < 0:
            raise ValueError("סכום ההצעה לא יכול להיות שלילי")
        return a

    @staticmethod
    def _date(v, label):
        if v:
            try:
                date.fromisoformat(v)
            except ValueError:
                raise ValueError(f"{label} לא תקין (פורמט: שנה-חודש-יום)")


    # ---------- scoring / daily actions / analytics / automation ----------
    def score_opp(self, o, today=None):
        """0-100 lead score with human-readable reasons. Open stages only."""
        today = today or date.today()
        if o["stage"] not in OPEN_STAGES:
            return 0, "cold", ["עסקה סגורה"]
        score = {"new": 20, "talked": 40, "quote_sent": 60}[o["stage"]]
        reasons = [f"שלב: {STAGES[o['stage']]}"]
        amount = o["quote_amount"] or 0
        for threshold, pts in ((10000, 20), (5000, 15), (2000, 10), (1, 5)):
            if amount >= threshold:
                score += pts
                reasons.append(f"סכום {money(amount)}")
                break
        if o["next_date"]:
            try:
                d = date.fromisoformat(o["next_date"])
                if d < today:
                    score += 15; reasons.append(f"באיחור {(today-d).days} ימים")
                elif d == today:
                    score += 10; reasons.append("פעולה להיום")
                elif (d - today).days <= 3:
                    score += 5; reasons.append("פעולה בקרוב")
            except ValueError:
                pass
        else:
            score -= 5; reasons.append("אין תאריך פעולה")
        if o["stage"] == "quote_sent" and o["quote_sent_date"]:
            try:
                age = (today - date.fromisoformat(o["quote_sent_date"])).days
                if age >= 3:
                    score += 10; reasons.append(f"הצעה ממתינה {age} ימים")
            except ValueError:
                pass
        try:
            stale_days = (today - date.fromisoformat(o["updated_at"])).days
            if stale_days > 14:
                score -= 10; reasons.append(f"לא עודכן {stale_days} ימים")
        except (ValueError, TypeError):
            pass
        score = max(0, min(100, score))
        label = "hot" if score >= 65 else "warm" if score >= 40 else "cold"
        return score, label, reasons

    def daily_actions(self, limit=15, today=None):
        today = today or date.today()
        rows = self.db.execute(
            "SELECT o.*, c.name AS client_name, c.phone AS client_phone, c.email AS client_email"
            " FROM opportunities o JOIN clients c ON c.id=o.client_id"
            " WHERE o.stage IN ('new','talked','quote_sent')").fetchall()
        ranked = []
        for o in rows:
            score, label, reasons = self.score_opp(o, today)
            # score x amount, sqrt-damped so deal size cannot swamp urgency
            rank = score * math.sqrt(o["quote_amount"] or 1000)
            ranked.append({"opp": o, "score": score, "label": label,
                           "reasons": reasons, "rank": rank})
        ranked.sort(key=lambda x: -x["rank"])
        return ranked[:limit]

    def analytics(self, today=None):
        today = today or date.today()
        funnel = []
        for stage in STAGES:
            r = self.db.execute(
                "SELECT COUNT(*) n, COALESCE(SUM(quote_amount),0) s FROM opportunities WHERE stage=?",
                (stage,)).fetchone()
            funnel.append({"stage": stage, "label": STAGES[stage], "count": r["n"], "value": r["s"]})
        counts = {f["stage"]: f["count"] for f in funnel}
        quoted = counts["quote_sent"] + counts["won"] + counts["lost"]
        won = self.db.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(quote_amount),0) s, AVG(quote_amount) a"
            " FROM opportunities WHERE stage='won'").fetchone()
        month_prefix = today.strftime("%Y-%m")
        revenue_month = self.db.execute(
            "SELECT COALESCE(SUM(quote_amount),0) s, COUNT(*) n FROM opportunities"
            " WHERE stage='won' AND closed_date LIKE ?", (month_prefix + "%",)).fetchone()
        stale = []
        for item in self.daily_actions(limit=1000, today=today):
            o = item["opp"]
            try:
                idle = (today - date.fromisoformat(o["updated_at"])).days
            except (ValueError, TypeError):
                idle = 0
            overdue_days = 0
            if o["next_date"]:
                try:
                    overdue_days = max(0, (today - date.fromisoformat(o["next_date"])).days)
                except ValueError:
                    pass
            if idle > 14 or overdue_days > 7:
                stale.append({**item, "idle_days": idle, "overdue_days": overdue_days})
        lost_reasons = self.db.execute(
            "SELECT lost_reason, COUNT(*) n FROM opportunities WHERE stage='lost'"
            " AND lost_reason<>'' GROUP BY lost_reason ORDER BY n DESC").fetchall()
        return {
            "funnel": funnel,
            "quote_to_won_rate": round(100 * counts["won"] / quoted) if quoted else None,
            "avg_deal": won["a"], "won_count": won["n"], "won_value": won["s"],
            "revenue_month": revenue_month["s"], "revenue_month_count": revenue_month["n"],
            "stale": stale, "lost_reasons": [dict(r) for r in lost_reasons],
        }

    def automation_matches(self, today=None):
        today = today or date.today()
        rows = self.db.execute(
            "SELECT o.*, c.name AS client_name FROM opportunities o JOIN clients c ON c.id=o.client_id"
            " WHERE o.stage IN ('new','talked','quote_sent')").fetchall()
        rules = [
            {"id": "quote_3d", "title": "הצעה נשלחה לפני 3+ ימים בלי סגירה",
             "action": "לקבוע פעולת מעקב דחופה להיום", "matches": []},
            {"id": "overdue_7d", "title": "פעולה באיחור של 7+ ימים",
             "action": "להסלים: לסמן דחוף ולקבוע להיום", "matches": []},
            {"id": "new_no_action", "title": "ליד חדש בלי פעולה הבאה",
             "action": "לקבוע שיחת היכרות למחר", "matches": []},
            {"id": "stale_14d", "title": "לא עודכן 14+ ימים",
             "action": "לסמן כקר ולשלוח הודעת החייאה", "matches": []},
        ]
        for o in rows:
            if o["stage"] == "quote_sent" and o["quote_sent_date"]:
                try:
                    if (today - date.fromisoformat(o["quote_sent_date"])).days >= 3:
                        rules[0]["matches"].append(o)
                except ValueError:
                    pass
            if o["next_date"]:
                try:
                    if (today - date.fromisoformat(o["next_date"])).days >= 7:
                        rules[1]["matches"].append(o)
                except ValueError:
                    pass
            if o["stage"] == "new" and not o["next_action"]:
                rules[2]["matches"].append(o)
            try:
                if (today - date.fromisoformat(o["updated_at"])).days > 14:
                    rules[3]["matches"].append(o)
            except (ValueError, TypeError):
                pass
        return rules

    def apply_automations(self, today=None):
        today = today or date.today()
        applied = 0
        for rule in self.automation_matches(today):
            for o in rule["matches"]:
                if rule["id"] == "quote_3d" and "מעקב דחוף" not in (o["next_action"] or ""):
                    self.db.execute("UPDATE opportunities SET next_action=?,next_date=?,updated_at=date('now') WHERE id=?",
                                    ("מעקב דחוף אחרי הצעה", today.isoformat(), o["id"]))
                    self.log(o["client_id"], o["id"], "automation", f"אוטומציה: מעקב דחוף אחרי הצעה ({o['title']})")
                    applied += 1
                elif rule["id"] == "overdue_7d" and not (o["next_action"] or "").startswith("דחוף:"):
                    self.db.execute("UPDATE opportunities SET next_action=?,next_date=?,updated_at=date('now') WHERE id=?",
                                    ("דחוף: " + (o["next_action"] or "לטפל"), today.isoformat(), o["id"]))
                    self.log(o["client_id"], o["id"], "automation", f"אוטומציה: הסלמת איחור ({o['title']})")
                    applied += 1
                elif rule["id"] == "new_no_action":
                    self.db.execute("UPDATE opportunities SET next_action=?,next_date=?,updated_at=date('now') WHERE id=?",
                                    ("שיחת היכרות", (today + timedelta(days=1)).isoformat(), o["id"]))
                    self.log(o["client_id"], o["id"], "automation", f"אוטומציה: נקבעה שיחת היכרות ({o['title']})")
                    applied += 1
        self.db.commit()
        return applied

    def validate_csv(self, text):
        """Dry-run validation report for bulk import. Does not write anything."""
        text = text.lstrip("﻿")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or "client_name" not in reader.fieldnames:
            return {"ok": 0, "errors": ["חסרה עמודת client_name"], "warnings": []}
        ok, errors, warnings = 0, [], []
        seen = set()
        for i, row in enumerate(reader, start=2):
            name = (row.get("client_name") or "").strip()
            row_bad = False
            if not name:
                errors.append(f"שורה {i}: חסר שם לקוח"); row_bad = True
            if name in seen:
                warnings.append(f"שורה {i}: לקוח כפול בקובץ ({name}) — יאוחד")
            seen.add(name)
            stage = (row.get("stage") or "new").strip()
            if stage not in STAGES:
                warnings.append(f"שורה {i}: שלב לא מוכר '{stage}' — יומר לליד חדש")
            bad = row_bad
            for field in ("next_date", "quote_sent_date"):
                v = (row.get(field) or "").strip()
                if v:
                    try:
                        date.fromisoformat(v)
                    except ValueError:
                        errors.append(f"שורה {i}: {field} לא תקין ({v})"); bad = True
            amt = (row.get("quote_amount") or "").strip()
            if amt:
                try:
                    if float(amt.replace(",", "")) < 0:
                        errors.append(f"שורה {i}: סכום שלילי"); bad = True
                except ValueError:
                    errors.append(f"שורה {i}: סכום לא מספרי ({amt})"); bad = True
            email = (row.get("email") or "").strip()
            if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
                errors.append(f"שורה {i}: אימייל לא תקין"); bad = True
            if not bad:
                ok += 1
        return {"ok": ok, "errors": errors, "warnings": warnings}

    def seed_demo(self):
        if self.db.execute("SELECT COUNT(*) n FROM clients").fetchone()["n"]:
            return
        t = date.today()
        demo = [
            ("דנה לוי (דמו)", "סטודיו דנה — עיצוב", "dana@example.co.il", "050-0000001",
             "לקוחת דמו בדיונית", "בניית אתר תדמית", "quote_sent", "לשלוח תזכורת על ההצעה",
             (t - timedelta(days=2)).isoformat(), 4900, (t - timedelta(days=5)).isoformat()),
            ("יוסי כהן (דמו)", "כהן שיפוצים", "yossi@example.co.il", "050-0000002",
             "לקוח דמו בדיוני", "אוטומציית לידים בוואטסאפ", "talked", "שיחת אבחון",
             t.isoformat(), 2990, ""),
            ("מיכל אברהם (דמו)", "קליניקת מיכל", "michal@example.co.il", "050-0000003",
             "לקוחת דמו בדיונית", "דף נחיתה + טופס לידים", "new", "שיחת היכרות",
             (t + timedelta(days=3)).isoformat(), None, ""),
            ("אבי שדה (דמו)", "שדה הובלות", "avi@example.co.il", "050-0000004",
             "לקוח דמו בדיוני", "מערכת תזכורות ללקוחות", "won", "", "", 1990,
             (t - timedelta(days=20)).isoformat()),
        ]
        for name, biz, email, phone, notes, title, stage, action, ndate, amount, qdate in demo:
            cid = self.add_client(name, biz, email, phone, notes)
            self.add_opp(cid, title, stage, action, ndate, amount, qdate)


def _csv_safe(v):
    if v is None:
        return ""
    s = str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):  # formula-injection guard
        s = "'" + s
    return s


def money(v):
    if v is None:
        return "—"
    return f"{v:,.0f} ₪" if float(v) == int(v) else f"{v:,.2f} ₪"


def esc(v):
    return html.escape(str(v if v is not None else ""), quote=True)


CSS = """
*{box-sizing:border-box}body{font-family:system-ui,'Segoe UI',Arial,sans-serif;background:#f4f6f8;
color:#1c2733;margin:0}header{background:#123a5c;color:#fff;padding:14px 20px;display:flex;
gap:18px;align-items:center;flex-wrap:wrap}header h1{font-size:20px;margin:0}
header nav a{color:#cfe6ff;text-decoration:none;margin-inline-end:14px;font-weight:600}
main{max-width:1020px;margin:22px auto;padding:0 16px 60px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:16px 0}
.card{background:#fff;border:1px solid #dde5ec;border-radius:12px;padding:16px}
.card .big{font-size:26px;font-weight:800}.card .lbl{color:#5a6b7a;font-size:13px}
section{background:#fff;border:1px solid #dde5ec;border-radius:12px;padding:16px;margin:14px 0}
h2{margin:4px 0 12px;font-size:17px}.overdue{border-inline-start:5px solid #d64545}
.today{border-inline-start:5px solid #e8a13a}.upcoming{border-inline-start:5px solid #3a7bd5}
table{width:100%;border-collapse:collapse}td,th{padding:8px 6px;border-bottom:1px solid #edf1f5;
text-align:right;vertical-align:top}.badge{display:inline-block;background:#e8f0f8;color:#123a5c;
border-radius:20px;padding:2px 10px;font-size:12px;font-weight:700}
.badge.won{background:#e2f4e5;color:#1d6b34}.badge.lost{background:#f3e2e2;color:#8a2b2b}
.badge.quote_sent{background:#fdf0d8;color:#8a5a12}
a{color:#14508c}button,.btn{background:#14508c;color:#fff;border:0;border-radius:8px;
padding:8px 16px;cursor:pointer;font-size:14px;text-decoration:none;display:inline-block}
button.ghost,.btn.ghost{background:#e8f0f8;color:#123a5c}button.danger{background:#c0392b}
input,select,textarea{width:100%;padding:9px;border:1px solid #c9d4df;border-radius:8px;margin:4px 0 12px}
label{font-weight:600;font-size:14px}.row{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:640px){.row{grid-template-columns:1fr}}
.err{background:#fdecec;border:1px solid #f0b4b4;padding:12px;border-radius:10px;margin:12px 0}
.ok{background:#e8f7ec;border:1px solid #a9dcb5;padding:12px;border-radius:10px;margin:12px 0}
.empty{color:#5a6b7a;padding:14px;text-align:center}.muted{color:#5a6b7a;font-size:13px}
.inline{display:inline}.small{padding:4px 10px;font-size:13px}
.badge.hot{background:#fde3d8;color:#9c3a10}.badge.warm{background:#fdf0d8;color:#8a5a12}
.badge.cold{background:#e2ecf7;color:#2c5a8a}.bar{background:#e8f0f8;border-radius:6px;height:16px}
.bar>div{background:#14508c;height:16px;border-radius:6px;min-width:2px}
@media print{header,button,.btn,form{display:none!important}body{background:#fff}
section{border:0}main{margin:0}}
"""


def page(title, body):
    return f"""<!DOCTYPE html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} — FollowUpDesk Pro</title><style>{CSS}</style></head><body>
<header><h1>FollowUpDesk Pro</h1><nav>
<a href="/">לוח בקרה</a><a href="/today">פעולות היום</a><a href="/clients">לקוחות</a><a href="/clients/new">לקוח חדש</a><a href="/analytics">אנליטיקה</a><a href="/automations">אוטומציות</a><a href="/report">דוח להדפסה</a>
<a href="/tools">ייבוא / גיבוי</a></nav></header><main>{body}</main></body></html>"""


def opp_row(o, show_client=True):
    stage_cls = o["stage"]
    client = f'<a href="/clients/{o["client_id"]}">{esc(o["client_name"])}</a><br>' if show_client and "client_name" in o.keys() else ""
    return f"""<tr><td>{client}<b>{esc(o['title'])}</b><br><span class="muted">{esc(o['next_action'])}</span></td>
<td><span class="badge {stage_cls}">{STAGES[o['stage']]}</span></td>
<td>{esc(o['next_date'] or '—')}</td><td>{money(o['quote_amount'])}</td>
<td><form class="inline" method="post" action="/opps/{o['id']}/snooze">
<button class="ghost small" name="days" value="1">דחה יום</button>
<button class="ghost small" name="days" value="3">+3</button></form>
<a class="btn ghost small" href="/opps/{o['id']}/edit">עריכה</a></td></tr>"""


def opp_table(rows, empty_text):
    if not rows:
        return f'<div class="empty">{empty_text}</div>'
    return "<table><tr><th>לקוח / הזדמנות</th><th>שלב</th><th>תאריך פעולה</th><th>סכום</th><th></th></tr>" \
        + "".join(opp_row(o) for o in rows) + "</table>"



SCORE_LABELS = {"hot": "🔥 חם", "warm": "🟡 חמים", "cold": "🔵 קר"}


def wa_link(phone, text):
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("0"):
        digits = "972" + digits[1:]
    if not digits:
        return ""
    return f"https://wa.me/{digits}?text={quote(text)}"


def message_templates(client, opp):
    """Copy-ready Hebrew follow-up templates, filled per client/opportunity."""
    name = (client["name"] or "").split(" (")[0]
    title = opp["title"] if opp else ""
    amount = money(opp["quote_amount"]) if opp and opp["quote_amount"] else ""
    return [
        ("מעקב אחרי הצעה (וואטסאפ)",
         f"היי {name}, מה שלומך? שלחתי לך הצעה על {title}"
         + (f" בסך {amount}" if amount else "")
         + ". הספקת לעבור עליה? אשמח לענות על כל שאלה ולסגור פרטים אחרונים."),
        ("תזכורת עדינה (וואטסאפ)",
         f"היי {name}, רק מזכיר בעדינות לגבי {title}. "
         "אם העיתוי לא מתאים עכשיו זה בסדר גמור, רק תגיד לי ואחזור אליך בזמן טוב יותר."),
        ("קריאה אחרונה (וואטסאפ)",
         f"היי {name}, אני סוגר את היומן לשבועות הקרובים ורוצה לשמור לך מקום ל{title}. "
         "רוצה שנתקדם, או שאשחרר את המקום?"),
        ("מעקב במייל",
         f"שלום {name},\n\nבהמשך לשיחתנו, שלחתי הצעה בנושא {title}"
         + (f" בסך {amount}" if amount else "")
         + ".\nאשמח לשמוע אם יש שאלות או התאמות נדרשות.\n\nתודה ובברכה"),
        ("תודה אחרי סגירה (וואטסאפ)",
         f"היי {name}, תודה שבחרת בי ל{title}! "
         "אני מתחיל לעבוד ואעדכן אותך בכל שלב. אם צריך משהו, אני כאן."),
        ("החייאת ליד ישן (וואטסאפ)",
         f"היי {name}, מזמן לא דיברנו. בזמנו דיברנו על {title} וזה לא התקדם. "
         "השתנה משהו? יש לי עכשיו פתרון מהיר ופשוט יותר, שווה שיחה קצרה?"),
    ]



def ranked_table(items):
    if not items:
        return '<div class="empty">אין הזדמנויות פתוחות. הוסף לקוח והזדמנות כדי להתחיל.</div>'
    rows = ""
    for i, item in enumerate(items, 1):
        o = item["opp"]
        rows += f"""<tr><td><b>{i}.</b></td>
<td><a href="/clients/{o['client_id']}">{esc(o['client_name'])}</a><br><b>{esc(o['title'])}</b><br>
<span class="muted">{esc(o['next_action'] or 'אין פעולה מוגדרת')} · {esc(o['next_date'] or 'בלי תאריך')}</span></td>
<td><span class="badge {item['label']}">{SCORE_LABELS[item['label']]} {item['score']}</span><br>
<span class="muted">{esc(' · '.join(item['reasons']))}</span></td>
<td>{money(o['quote_amount'])}</td>
<td><form class="inline" method="post" action="/opps/{o['id']}/snooze">
<button class="ghost small" name="days" value="1">דחה יום</button></form>
<a class="btn ghost small" href="/clients/{o['client_id']}">פתח + הודעה</a></td></tr>"""
    return "<table><tr><th>#</th><th>לקוח / פעולה</th><th>ניקוד ולמה</th><th>סכום</th><th></th></tr>" + rows + "</table>"



def templates_html(client, opp):
    if opp is None:
        return '<div class="empty">הוסף הזדמנות כדי לקבל תבניות מותאמות.</div>'
    blocks = ""
    for title, text in message_templates(client, opp):
        wa = wa_link(client["phone"], text)
        wa_btn = f'<a class="btn small" target="_blank" href="{esc(wa)}">פתח בוואטסאפ</a>' if wa else ""
        blocks += f"""<details style="margin:10px 0"><summary><b>{esc(title)}</b></summary>
<textarea rows="4" readonly onclick="this.select()">{esc(text)}</textarea>
{wa_btn} <form class="inline" method="post" action="/clients/{client['id']}/note">
<input type="hidden" name="text" value="נשלחה הודעת מעקב: {esc(title)}">
<button class="ghost small">תעד שנשלחה</button></form></details>"""
    return blocks


class Handler(BaseHTTPRequestHandler):
    store = None
    lock = threading.Lock()  # serialize DB access across threads

    def _origin_ok(self):
        # CSRF / DNS-rebinding guard for state-changing requests:
        # Host must be loopback, and a present Origin must match it.
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        origin = self.headers.get("Origin")
        if origin:
            return urlparse(origin).hostname in ("127.0.0.1", "localhost")
        return True

    def log_message(self, *a):
        pass

    def send_html(self, body, status=200):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, to):
        self.send_response(303)
        self.send_header("Location", to)
        self.end_headers()

    def form(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8", "replace")
        return {k: v[0] for k, v in parse_qs(raw).items()}

    # ---------- GET ----------
    def do_GET(self):
        with self.lock:
            self._get()

    def _get(self):
        u = urlparse(self.path)
        path, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}
        s = self.store
        try:
            if path == "/":
                d = s.dashboard()
                win = f"{d['win_rate']}%" if d["win_rate"] is not None else "—"
                body = f"""<div class="cards">
<div class="card"><div class="big">{money(d['pipeline_value'])}</div><div class="lbl">ערך צנרת פתוחה ({d['pipeline_count']} הצעות עם סכום)</div></div>
<div class="card"><div class="big">{len(d['overdue'])}</div><div class="lbl">פעולות באיחור</div></div>
<div class="card"><div class="big">{len(d['today'])}</div><div class="lbl">פעולות להיום</div></div>
<div class="card"><div class="big">{win}</div><div class="lbl">אחוז סגירה (נסגרו מתוך שנסגרו+אבודים)</div></div>
<div class="card"><div class="big">{money(d['won_value'])}</div><div class="lbl">נסגר בהצלחה ({d['won_count']} עסקאות)</div></div>
<div class="card"><div class="big">{d['clients']}</div><div class="lbl">לקוחות</div></div></div>
<p class="muted">גיבוי אחרון: {esc(d['last_backup'] or 'טרם בוצע — מומלץ לגבות מעמוד ייבוא / גיבוי')}</p>
<section><h2>הפעולות החשובות עכשיו (לפי ניקוד × סכום)</h2>{ranked_table(s.daily_actions(5))}
<p><a href="/today">לרשימה המלאה ←</a></p></section>
<section class="overdue"><h2>באיחור — לטפל עכשיו</h2>{opp_table(d['overdue'],'אין פעולות באיחור. כל הכבוד!')}</section>
<section class="today"><h2>להיום</h2>{opp_table(d['today'],'אין פעולות להיום.')}</section>
<section class="upcoming"><h2>בקרוב</h2>{opp_table(d['upcoming'],'אין פעולות מתוכננות. הוסף תאריך פעולה הבאה לכל הזדמנות פתוחה.')}</section>"""
                self.send_html(page("לוח בקרה", body))
            elif path == "/clients":
                rows = s.list_clients(q.get("q", ""), q.get("stage", ""), q.get("filter", ""), q.get("tag", ""))
                stage_opts = "".join(f'<option value="{k}"{" selected" if q.get("stage")==k else ""}>{v}</option>'
                                     for k, v in STAGES.items())
                items = ""
                for c, opps in rows:
                    badges = " ".join(f'<span class="badge {o["stage"]}">{STAGES[o["stage"]]}</span>' for o in opps) \
                        or '<span class="muted">אין הזדמנויות</span>'
                    nxt = min([o["next_date"] for o in opps if o["next_date"] and o["stage"] in OPEN_STAGES], default="—")
                    items += f"""<tr><td><a href="/clients/{c['id']}"><b>{esc(c['name'])}</b></a><br>
<span class="muted">{esc(c['business'])}</span></td><td dir="ltr">{esc(c['phone'])}</td>
<td>{badges}</td><td>{esc(nxt)}</td></tr>"""
                body = f"""<section><h2>לקוחות</h2>
<form method="get"><div class="row"><div><label>חיפוש לפי שם או עסק</label>
<input name="q" value="{esc(q.get('q',''))}"><label>תגית</label><input name="tag" value="{esc(q.get('tag',''))}"></div>
<div><label>סינון</label><select name="filter">
<option value="">הכול</option>
<option value="open"{" selected" if q.get('filter')=='open' else ''}>רק פתוחים</option>
<option value="overdue"{" selected" if q.get('filter')=='overdue' else ''}>רק באיחור</option></select></div></div>
<div class="row"><div><label>שלב</label><select name="stage"><option value="">כל השלבים</option>{stage_opts}</select></div>
<div><label>&nbsp;</label><button>סנן</button> <a class="btn" href="/clients/new">לקוח חדש +</a></div></div></form>
{('<table><tr><th>לקוח</th><th>טלפון</th><th>שלבים</th><th>פעולה הבאה</th></tr>'+items+'</table>') if items else '<div class="empty">לא נמצאו לקוחות. הוסף לקוח ראשון או שנה את הסינון.</div>'}
</section>"""
                self.send_html(page("לקוחות", body))
            elif path == "/clients/new":
                self.send_html(page("לקוח חדש", client_form("/clients/new", {})))
            elif re.match(r"^/clients/(\d+)$", path):
                cid = int(path.split("/")[2])
                c = s.get_client(cid)
                if not c:
                    return self.send_html(page("לא נמצא", '<div class="err">הלקוח לא נמצא.</div>'), 404)
                opps = s.opps_for(cid)
                opp_html = ""
                for o in opps:
                    stage_opts = "".join(f'<option value="{k}"{" selected" if o["stage"]==k else ""}>{v}</option>'
                                         for k, v in STAGES.items())
                    opp_html += f"""<tr><td><b>{esc(o['title'])}</b><br><span class="muted">{esc(o['next_action'])}</span></td>
<td><form class="inline" method="post" action="/opps/{o['id']}/stage">
<select name="stage" onchange="this.form.submit()" style="width:auto;margin:0">{stage_opts}</select></form></td>
<td>{esc(o['next_date'] or '—')}</td><td>{money(o['quote_amount'])}<br>
<span class="muted">{esc(o['quote_sent_date'])}</span></td>
<td><a class="btn ghost small" href="/opps/{o['id']}/edit">עריכה</a>
<form class="inline" method="post" action="/opps/{o['id']}/delete"
onsubmit="return confirm('למחוק את ההזדמנות?')"><button class="danger small">מחק</button></form></td></tr>"""
                acts = "".join(f"<tr><td class='muted'>{esc(a['created_at'])}</td><td>{esc(a['text'])}</td></tr>"
                               for a in s.activities_for(cid))
                msg = f'<div class="ok">{esc(q["msg"])}</div>' if q.get("msg") else ""
                body = f"""{msg}<section><h2>{esc(c['name'])}</h2>
<p>{esc(c['business'])}<br><span dir="ltr">{esc(c['email'])}</span> · <span dir="ltr">{esc(c['phone'])}</span></p>
<p>{esc(c['notes'])}</p><p class="muted">תגיות: {esc(c["tags"] or "—")}</p>
<a class="btn ghost" href="/clients/{cid}/edit">עריכת פרטים</a>
<form class="inline" method="post" action="/clients/{cid}/delete"
onsubmit="return confirm('למחוק את הלקוח וכל ההזדמנויות שלו? אי אפשר לבטל.')">
<button class="danger">מחיקת לקוח</button></form></section>
<section><h2>הזדמנויות</h2>
{('<table><tr><th>כותרת</th><th>שלב</th><th>פעולה הבאה</th><th>הצעה</th><th></th></tr>'+opp_html+'</table>') if opp_html else '<div class="empty">אין עדיין הזדמנויות ללקוח זה.</div>'}
<h2 style="margin-top:20px">הזדמנות חדשה</h2>{opp_form(f'/clients/{cid}/opps', {})}</section>
<section><h2>תבניות הודעות מעקב (מוכנות להעתקה)</h2>{templates_html(c, opps[0] if opps else None)}</section>
<section><h2>היסטוריית פעילות</h2>
<form method="post" action="/clients/{cid}/note"><div class="row">
<div><input name="text" placeholder="הוסף הערה להיסטוריה..." required></div>
<div><button>הוסף הערה</button></div></div></form>
<table>{acts or '<tr><td class="empty">אין פעילות מתועדת.</td></tr>'}</table></section>"""
                self.send_html(page(c["name"], body))
            elif re.match(r"^/clients/(\d+)/edit$", path):
                cid = int(path.split("/")[2])
                c = s.get_client(cid)
                if not c:
                    return self.send_html(page("לא נמצא", '<div class="err">הלקוח לא נמצא.</div>'), 404)
                self.send_html(page("עריכת לקוח", client_form(f"/clients/{cid}/edit", dict(c))))
            elif re.match(r"^/opps/(\d+)/edit$", path):
                oid = int(path.split("/")[2])
                o = s.get_opp(oid)
                if not o:
                    return self.send_html(page("לא נמצא", '<div class="err">ההזדמנות לא נמצאה.</div>'), 404)
                self.send_html(page("עריכת הזדמנות",
                                    f"<section><h2>עריכת הזדמנות</h2>{opp_form(f'/opps/{oid}/edit', dict(o))}</section>"))

            elif path == "/today":
                body = f"""<section><h2>פעולות היום — מדורגות לפי ניקוד ליד × סכום</h2>
<p class="muted">הניקוד (0–100) משלב שלב, סכום, דחיפות וזמן המתנה להצעה. הסכום ממותן בשורש
כדי שעסקה גדולה לא תדרוס דחיפות. ליד כל שורה כתוב למה היא מדורגת שם.</p>
{ranked_table(s.daily_actions(25))}</section>"""
                self.send_html(page("פעולות היום", body))
            elif path == "/analytics":
                a = s.analytics()
                maxn = max([f["count"] for f in a["funnel"]] + [1])
                funnel = "".join(
                    f"""<tr><td>{f['label']}</td><td>{f['count']}</td><td>{money(f['value'])}</td>
<td style="width:40%"><div class="bar"><div style="width:{round(100*f['count']/maxn)}%"></div></div></td></tr>"""
                    for f in a["funnel"])
                stale_rows = "".join(
                    f"""<tr><td><a href="/clients/{x['opp']['client_id']}">{esc(x['opp']['client_name'])}</a></td>
<td>{esc(x['opp']['title'])}</td><td>{x['idle_days']} ימים בלי עדכון</td>
<td>{x['overdue_days']} ימי איחור</td><td>{money(x['opp']['quote_amount'])}</td></tr>"""
                    for x in a["stale"])
                reasons = "".join(f"<li>{esc(r['lost_reason'])} — {r['n']}</li>" for r in a["lost_reasons"])
                conv = f"{a['quote_to_won_rate']}%" if a["quote_to_won_rate"] is not None else "—"
                body = f"""<div class="cards">
<div class="card"><div class="big">{money(a['revenue_month'])}</div>
<div class="lbl">הכנסה שנסגרה החודש ({a['revenue_month_count']} עסקאות, לפני חשבונית/תשלום)</div></div>
<div class="card"><div class="big">{money(a['avg_deal']) if a['avg_deal'] else '—'}</div>
<div class="lbl">גודל עסקה ממוצע (נסגרו)</div></div>
<div class="card"><div class="big">{conv}</div><div class="lbl">המרה מהצעה לסגירה</div></div>
<div class="card"><div class="big">{len(a['stale'])}</div><div class="lbl">לידים תקועים</div></div></div>
<section><h2>משפך לפי שלב</h2><table><tr><th>שלב</th><th>כמות</th><th>ערך</th><th></th></tr>{funnel}</table></section>
<section><h2>לידים תקועים (14+ ימים בלי עדכון או 7+ ימי איחור)</h2>
{('<table><tr><th>לקוח</th><th>הזדמנות</th><th>קיפאון</th><th>איחור</th><th>סכום</th></tr>'+stale_rows+'</table>') if stale_rows else '<div class="empty">אין לידים תקועים.</div>'}</section>
<section><h2>סיבות הפסד</h2>{('<ul>'+reasons+'</ul>') if reasons else '<div class="empty">עדיין לא תועדו סיבות הפסד. מלא סיבת הפסד בעריכת הזדמנות אבודה.</div>'}</section>"""
                self.send_html(page("אנליטיקה", body))
            elif path == "/automations":
                msg = f'<div class="ok">{esc(q["msg"])}</div>' if q.get("msg") else ""
                blocks = ""
                for rule in s.automation_matches():
                    matches = "".join(
                        f"""<tr><td><a href="/clients/{o['client_id']}">{esc(o['client_name'])}</a></td>
<td>{esc(o['title'])}</td><td>{STAGES[o['stage']]}</td><td>{money(o['quote_amount'])}</td></tr>"""
                        for o in rule["matches"])
                    blocks += f"""<section><h2>{esc(rule['title'])} ({len(rule['matches'])})</h2>
<p class="muted">פעולת האוטומציה: {esc(rule['action'])}</p>
{('<table><tr><th>לקוח</th><th>הזדמנות</th><th>שלב</th><th>סכום</th></tr>'+matches+'</table>') if matches else '<div class="empty">אין התאמות כרגע.</div>'}</section>"""
                body = f"""{msg}<section><h2>אוטומציות מעקב</h2>
<p>הכללים בודקים את הצנרת ומציפים מי צריך טיפול. לחיצה על ההפעלה באמת קובעת פעולות
ותאריכים ומתעדת בהיסטוריה — לא רק מציגה.</p>
<form method="post" action="/automations/apply"><button>הפעל אוטומציות עכשיו</button></form></section>{blocks}"""
                self.send_html(page("אוטומציות", body))
            elif path == "/report":
                d = s.dashboard(); a = s.analytics()
                body = f"""<section><h2>דוח צנרת — {date.today().isoformat()}</h2>
<p>ערך צנרת פתוחה: <b>{money(d['pipeline_value'])}</b> · באיחור: <b>{len(d['overdue'])}</b> ·
להיום: <b>{len(d['today'])}</b> · נסגר החודש: <b>{money(a['revenue_month'])}</b></p>
<button onclick="window.print()">הדפס / שמור כ־PDF</button>
<h2 style="margin-top:18px">פעולות מדורגות</h2>{ranked_table(s.daily_actions(25))}
<h2 style="margin-top:18px">באיחור</h2>{opp_table(d['overdue'],'אין איחורים.')}
<h2 style="margin-top:18px">בקרוב</h2>{opp_table(d['upcoming'],'אין פעולות מתוכננות.')}</section>"""
                self.send_html(page("דוח צנרת", body))
            elif path == "/tools":
                msg = f'<div class="ok">{esc(q["msg"])}</div>' if q.get("msg") else ""
                err = f'<div class="err">{esc(q["err"])}</div>' if q.get("err") else ""
                body = f"""{msg}{err}<section><h2>ייצוא וגיבוי</h2>
<p><a class="btn" href="/export.csv">הורד CSV (נפתח באקסל, עברית תקינה)</a>
<a class="btn" href="/backup.json">הורד גיבוי JSON מלא</a></p>
<p class="muted">גיבוי אחרון: {esc(s.meta_get('last_backup','') or 'טרם בוצע')}. הנתונים נשמרים רק במחשב הזה.</p></section>
<section><h2>ייבוא CSV</h2><p class="muted">עמודות: client_name, business, email, phone, notes,
opp_title, stage, next_action, next_date, quote_amount, quote_sent_date</p>
<form method="post" action="/import.csv"><textarea name="csv" rows="8" dir="ltr"
placeholder="client_name,business,email,phone,notes,opp_title,stage,next_action,next_date,quote_amount,quote_sent_date"></textarea>
<button>ייבא</button> <button class="ghost" formaction="/validate.csv">בדוק לפני ייבוא</button></form></section>
<section><h2>שחזור מגיבוי</h2>
<p class="err">שחזור מחליף את כל הנתונים הנוכחיים. הורד גיבוי קודם אם יש ספק.</p>
<form method="post" action="/restore" onsubmit="return confirm('להחליף את כל הנתונים בגיבוי?')">
<textarea name="backup" rows="8" dir="ltr" placeholder="הדבק כאן את תוכן קובץ הגיבוי"></textarea>
<button class="danger">שחזר גיבוי</button></form></section>"""
                self.send_html(page("ייבוא / גיבוי", body))
            elif path == "/export.csv":
                data = s.export_csv().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", "attachment; filename=followupdesk.csv")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif path == "/backup.json":
                data = s.backup_json().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Disposition", "attachment; filename=followupdesk-backup.json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_html(page("לא נמצא", '<div class="err">העמוד לא נמצא.</div>'), 404)
        except Exception as e:
            self.send_html(page("שגיאה", f'<div class="err">{esc(e)}</div>'), 500)

    # ---------- POST ----------
    def do_POST(self):
        if not self._origin_ok():
            self.send_html(page("נדחה", '<div class="err">הבקשה נדחתה מטעמי אבטחה.</div>'), 403)
            return
        with self.lock:
            self._post()

    def _post(self):
        path = urlparse(self.path).path
        f = self.form()
        s = self.store
        try:
            if path == "/clients/new":
                cid = s.add_client(f.get("name", ""), f.get("business", ""), f.get("email", ""),
                                   f.get("phone", ""), f.get("notes", ""), f.get("tags", ""))
                if f.get("opp_title", "").strip():
                    s.add_opp(cid, f["opp_title"], f.get("stage", "new"), f.get("next_action", ""),
                              f.get("next_date", ""), f.get("quote_amount") or None,
                              f.get("quote_sent_date", ""))
                self.redirect(f"/clients/{cid}?msg=" + quote("הלקוח נוסף בהצלחה"))
            elif re.match(r"^/clients/(\d+)/edit$", path):
                cid = int(path.split("/")[2])
                s.update_client(cid, f.get("name", ""), f.get("business", ""), f.get("email", ""),
                                f.get("phone", ""), f.get("notes", ""), f.get("tags", ""))
                self.redirect(f"/clients/{cid}?msg=" + quote("הפרטים עודכנו"))
            elif re.match(r"^/clients/(\d+)/delete$", path):
                s.delete_client(int(path.split("/")[2]))
                self.redirect("/clients")
            elif re.match(r"^/clients/(\d+)/opps$", path):
                cid = int(path.split("/")[2])
                s.add_opp(cid, f.get("title", ""), f.get("stage", "new"), f.get("next_action", ""),
                          f.get("next_date", ""), f.get("quote_amount") or None, f.get("quote_sent_date", ""))
                self.redirect(f"/clients/{cid}?msg=" + quote("ההזדמנות נוספה"))
            elif re.match(r"^/clients/(\d+)/note$", path):
                cid = int(path.split("/")[2])
                if f.get("text", "").strip():
                    s.log(cid, None, "note", f["text"].strip())
                self.redirect(f"/clients/{cid}")
            elif re.match(r"^/opps/(\d+)/edit$", path):
                oid = int(path.split("/")[2])
                s.update_opp(oid, f.get("title", ""), f.get("stage", "new"), f.get("next_action", ""),
                             f.get("next_date", ""), f.get("quote_amount") or None, f.get("quote_sent_date", ""), f.get("lost_reason", ""))
                self.redirect(f"/clients/{s.get_opp(oid)['client_id']}?msg=" + quote("ההזדמנות עודכנה"))
            elif re.match(r"^/opps/(\d+)/stage$", path):
                oid = int(path.split("/")[2])
                s.set_stage(oid, f.get("stage", "new"))
                self.redirect(f"/clients/{s.get_opp(oid)['client_id']}")
            elif re.match(r"^/opps/(\d+)/snooze$", path):
                s.snooze(int(path.split("/")[2]), int(f.get("days", 1)))
                self.redirect("/")
            elif re.match(r"^/opps/(\d+)/delete$", path):
                oid = int(path.split("/")[2])
                cid = s.get_opp(oid)["client_id"]
                s.delete_opp(oid)
                self.redirect(f"/clients/{cid}")
            elif path == "/automations/apply":
                n = s.apply_automations()
                self.redirect("/automations?msg=" + quote(f"הופעלו {n} פעולות אוטומציה"))
            elif path == "/validate.csv":
                r = s.validate_csv(f.get("csv", ""))
                errs = "".join(f"<li>{esc(e)}</li>" for e in r["errors"])
                warns = "".join(f"<li>{esc(w)}</li>" for w in r["warnings"])
                body = f"""<section><h2>דוח בדיקת ייבוא</h2>
<p>שורות תקינות: <b>{r['ok']}</b> · שגיאות: <b>{len(r['errors'])}</b> · אזהרות: <b>{len(r['warnings'])}</b></p>
{('<h3>שגיאות</h3><ul>'+errs+'</ul>') if errs else '<div class="ok">אין שגיאות. אפשר לייבא.</div>'}
{('<h3>אזהרות</h3><ul>'+warns+'</ul>') if warns else ''}
<p><a href="/tools">חזרה לייבוא</a></p></section>"""
                self.send_html(page("דוח בדיקת ייבוא", body))
            elif path == "/import.csv":
                r = s.import_csv(f.get("csv", ""))
                self.redirect("/tools?msg=" + quote(
                    f"יובאו {r['clients']} לקוחות ו־{r['opportunities']} הזדמנויות, דולגו {r['skipped']} שורות"))
            elif path == "/restore":
                r = s.restore_json(f.get("backup", ""))
                self.redirect("/tools?msg=" + quote(
                    f"השחזור הצליח: {r['clients']} לקוחות, {r['opportunities']} הזדמנויות"))
            else:
                self.send_html(page("לא נמצא", '<div class="err">העמוד לא נמצא.</div>'), 404)
        except ValueError as e:
            self.send_html(page("שגיאת קלט",
                                f'<div class="err">{esc(e)}</div><p><a href="javascript:history.back()">חזרה לטופס</a></p>'), 400)
        except Exception as e:
            self.send_html(page("שגיאה", f'<div class="err">{esc(e)}</div>'), 500)


def client_form(action, v):
    opp_block = ""
    if action == "/clients/new":
        opp_block = f"<h2 style='margin-top:22px'>הזדמנות ראשונה (לא חובה)</h2>{opp_fields({}, 'new_client')}"
    return f"""<section><h2>{'לקוח חדש' if action=='/clients/new' else 'עריכת לקוח'}</h2>
<form method="post" action="{action}">
<label>שם הלקוח *</label><input name="name" required value="{esc(v.get('name',''))}">
<div class="row"><div><label>שם העסק</label><input name="business" value="{esc(v.get('business',''))}"></div>
<div><label>טלפון</label><input name="phone" dir="ltr" value="{esc(v.get('phone',''))}"></div></div>
<label>אימייל</label><input name="email" type="email" dir="ltr" value="{esc(v.get('email',''))}">
<label>הערות</label><textarea name="notes" rows="3">{esc(v.get('notes',''))}</textarea>
<label>תגיות (מופרדות בפסיק)</label><input name="tags" value="{esc(v.get('tags',''))}"
placeholder="למשל: חם, מרפאה, חוזר">
{opp_block}<button>שמור</button></form></section>"""


def opp_fields(v, prefix=""):
    stage_opts = "".join(f'<option value="{k}"{" selected" if v.get("stage")==k else ""}>{lbl}</option>'
                         for k, lbl in STAGES.items())
    title_name = "opp_title" if prefix == "new_client" else "title"
    return f"""
<label>כותרת ההזדמנות</label><input name="{title_name}" value="{esc(v.get('title',''))}"
placeholder="למשל: בניית אתר / אוטומציית לידים">
<div class="row"><div><label>שלב</label><select name="stage">{stage_opts}</select></div>
<div><label>סכום הצעה (₪)</label><input name="quote_amount" type="number" min="0" step="any"
value="{esc(v.get('quote_amount') if v.get('quote_amount') is not None else '')}"></div></div>
<label>הפעולה הבאה</label><input name="next_action" value="{esc(v.get('next_action',''))}"
placeholder="למשל: לשלוח תזכורת / שיחת אבחון">
<label>סיבת הפסד (אם אבוד)</label><input name="lost_reason" value="{esc(v.get('lost_reason',''))}"
placeholder="למשל: מחיר / עיתוי / בחר מתחרה">
<div class="row"><div><label>תאריך הפעולה הבאה</label>
<input name="next_date" type="date" value="{esc(v.get('next_date',''))}"></div>
<div><label>תאריך שליחת ההצעה</label>
<input name="quote_sent_date" type="date" value="{esc(v.get('quote_sent_date',''))}"></div></div>"""


def opp_form(action, v):
    return f'<form method="post" action="{action}">{opp_fields(v)}<button>שמור הזדמנות</button></form>'


def main(argv=None):
    p = argparse.ArgumentParser(description="FollowUpDesk Pro")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--db", default=os.environ.get("FOLLOWUPDESK_DB", "followupdesk.db"))
    p.add_argument("--no-seed", action="store_true", help="do not add fictional demo data on first run")
    args = p.parse_args(argv)
    store = Store(args.db)
    if not args.no_seed:
        store.seed_demo()
    Handler.store = store
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"FollowUpDesk Pro {APP_VERSION} running at http://127.0.0.1:{args.port} (db: {args.db})")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
