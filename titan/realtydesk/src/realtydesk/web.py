"""Hebrew RTL local web UI for RealtyDesk (standard library only).

Security model (same pattern as sibling TITAN products):
* An auth token of at least 16 characters is mandatory; the server
  refuses to start without one.
* Auth is ``Authorization: Bearer <token>`` or a session cookie issued
  by ``POST /login`` (token in the form body, never in a URL).
  Comparison uses hmac.compare_digest; sessions expire after 12h.
* Every POST requires a CSRF token (HMAC under a separate random
  server secret). Host header allowlist blocks DNS rebinding.
* Failed logins are throttled per IP; bodies capped at 256 KiB;
  all user data HTML-escaped; CSP/nosniff/frame-deny headers;
  request logging disabled; token never in URLs or pages.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import secrets
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import reports, services
from .domain import (
    CLIENT_STATUSES, FEATURES, FEATURE_LABELS_HE, KIND_LABELS_HE,
    LISTING_LABELS_HE, PROPERTY_STATUS_LABELS_HE, STATUS_LABELS_HE,
    Client, Property, format_ils, format_rooms, whatsapp_message,
)
from .errors import NotFoundError, ValidationError

MAX_BODY_BYTES = 256 * 1024
MIN_TOKEN_LENGTH = 16
SESSION_TTL_SECONDS = 12 * 3600
MAX_SESSIONS = 64
LOGIN_MAX_FAILURES = 5
LOGIN_DELAY_BASE_SECONDS = 0.5
LOGIN_DELAY_MAX_SECONDS = 8.0

_CSS = """
body{font-family:system-ui,Arial,sans-serif;background:#f4f6f8;color:#17202a;
margin:0;padding:20px}main{max-width:1080px;margin:auto}
h1{font-size:26px}h2{font-size:20px;margin-top:28px}
.card{background:#fff;border:1px solid #dde3e8;border-radius:12px;
padding:16px;margin:12px 0;box-shadow:0 1px 3px rgba(0,0,0,.05)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.num{font-size:30px;font-weight:700}.muted{color:#5d6d7e}
table{width:100%;border-collapse:collapse;background:#fff}
th,td{border-bottom:1px solid #e5e8eb;padding:8px;text-align:right}
input,select,textarea{padding:8px;border:1px solid #b8c2cc;border-radius:8px;
margin:4px 0;width:100%;box-sizing:border-box}
button{background:#0b6e4f;color:#fff;border:0;border-radius:8px;
padding:10px 18px;cursor:pointer;font-size:15px}
label{font-size:13px;color:#34495e}.score{font-weight:700;color:#0b6e4f}
.warn{color:#b03a2e}.overdue{color:#b03a2e;font-weight:700}
nav a{margin-left:14px;color:#0b6e4f;font-weight:600;text-decoration:none}
pre{white-space:pre-wrap;background:#eef7f2;padding:12px;border-radius:8px}
"""


def esc(value):
    return html.escape(str(value), quote=True)


def _page(title, body):
    return ("<!DOCTYPE html><html lang=\"he\" dir=\"rtl\"><head>"
            "<meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,"
            "initial-scale=1\">"
            f"<title>{esc(title)} — RealtyDesk</title>"
            f"<style>{_CSS}</style></head><body><main>"
            "<nav><a href=\"/\">לוח בקרה</a><a href=\"/clients\">לקוחות</a>"
            "<a href=\"/properties\">נכסים</a><a href=\"/matches\">התאמות</a>"
            "<a href=\"/due\">מי להתקשר היום</a></nav>"
            f"{body}</main></body></html>")


def _login_page(csrf, error=""):
    err = f"<p class=\"warn\">{esc(error)}</p>" if error else ""
    return ("<!DOCTYPE html><html lang=\"he\" dir=\"rtl\"><head>"
            "<meta charset=\"utf-8\"><title>כניסה — RealtyDesk</title>"
            f"<style>{_CSS}</style></head><body><main>"
            "<h1>RealtyDesk</h1><div class=\"card\">"
            "<p>הזינו את קוד הגישה שהוצג בהפעלת השרת.</p>" + err +
            "<form method=\"post\" action=\"/login\">"
            f"<input type=\"hidden\" name=\"csrf_token\" value=\"{esc(csrf)}\">"
            "<label>קוד גישה<input type=\"password\" name=\"token\" "
            "autocomplete=\"current-password\" required></label>"
            "<button type=\"submit\">כניסה</button></form></div>"
            "</main></body></html>")


class _State:
    def __init__(self, store, token, host):
        if not token or len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"token must be at least {MIN_TOKEN_LENGTH} characters")
        self.store = store
        self.token = token
        self.secret = secrets.token_bytes(32)
        self.sessions = {}          # sid -> expiry epoch
        self.failures = {}          # ip -> (count, last_epoch)
        self.lock = threading.Lock()
        allowed = {"localhost", "127.0.0.1", "::1"}
        if host and host not in ("0.0.0.0", "::"):
            allowed.add(host.lower())
        self.allowed_hosts = allowed

    def csrf_for(self, label):
        return hmac.new(self.secret, label.encode(),
                        hashlib.sha256).hexdigest()

    def check_csrf(self, label, supplied):
        return bool(supplied) and hmac.compare_digest(
            self.csrf_for(label), supplied)

    def token_ok(self, supplied):
        return bool(supplied) and hmac.compare_digest(
            self.token.encode(), supplied.encode())

    def new_session(self):
        sid = secrets.token_urlsafe(32)
        with self.lock:
            now = time.time()
            self.sessions = {k: v for k, v in self.sessions.items()
                             if v > now}
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[sid] = now + SESSION_TTL_SECONDS
        return sid

    def session_ok(self, sid):
        if not sid:
            return False
        with self.lock:
            expiry = self.sessions.get(sid, 0)
            if expiry <= time.time():
                self.sessions.pop(sid, None)
                return False
            return True

    def drop_session(self, sid):
        with self.lock:
            self.sessions.pop(sid, None)

    def throttle(self, ip):
        with self.lock:
            count, _ = self.failures.get(ip, (0, 0))
        if count >= LOGIN_MAX_FAILURES:
            delay = min(LOGIN_DELAY_BASE_SECONDS
                        * (2 ** (count - LOGIN_MAX_FAILURES)),
                        LOGIN_DELAY_MAX_SECONDS)
            time.sleep(delay)

    def note_failure(self, ip):
        with self.lock:
            count, _ = self.failures.get(ip, (0, 0))
            self.failures[ip] = (count + 1, time.time())

    def note_success(self, ip):
        with self.lock:
            self.failures.pop(ip, None)


def _feature_checkboxes(name, selected=()):
    boxes = []
    for feat in FEATURES:
        checked = " checked" if feat in selected else ""
        boxes.append(
            f"<label style=\"display:inline-block;margin:4px\">"
            f"<input type=\"checkbox\" name=\"{name}\" value=\"{feat}\""
            f"{checked} style=\"width:auto\"> {FEATURE_LABELS_HE[feat]}</label>")
    return "".join(boxes)


def _dashboard_body(state):
    data = services.dashboard(state.store)
    cards = [
        ("לקוחות פתוחים", data["clients_open"]),
        ("נכסים פעילים", data["properties_active"]),
        ("התאמות", data["matches_total"]),
        ("מעקבים באיחור", data["overdue_follow_ups"]),
        ("להתקשר היום", data["due_today"]),
        ("בלי התאמה", data["clients_without_matches"]),
    ]
    grid = "".join(
        f"<div class=\"card\"><div class=\"num\">{n}</div>"
        f"<div class=\"muted\">{esc(label)}</div></div>"
        for label, n in cards)
    pipeline = " | ".join(
        f"{STATUS_LABELS_HE[s]}: {n}" for s, n in data["pipeline"].items())
    body = (f"<h1>לוח בקרה — {esc(data['date'])}</h1>"
            f"<div class=\"grid\">{grid}</div>"
            f"<div class=\"card\">צנרת לקוחות: {esc(pipeline)}</div>")
    due = services.call_back_list(state.store)
    body += "<h2>מי להתקשר אליו היום</h2>" + _due_table(due)
    matches = services.every_match(state.store)[:10]
    body += "<h2>התאמות מובילות</h2>" + _matches_html(matches, state)
    return body


def _due_table(due):
    if not due:
        return "<div class=\"card\">אין לקוחות שצריך לחזור אליהם היום. 🎉</div>"
    rows = []
    today = date.today()
    for c in due:
        overdue = c.follow_up_date and c.follow_up_date < today
        cls = " class=\"overdue\"" if overdue else ""
        rows.append(
            f"<tr><td>{esc(c.name)}</td><td dir=\"ltr\">{esc(c.phone)}</td>"
            f"<td>{esc(STATUS_LABELS_HE[c.status])}</td>"
            f"<td{cls}>{esc(c.follow_up_date.isoformat())}</td></tr>")
    return ("<table><tr><th>לקוח</th><th>טלפון</th><th>סטטוס</th>"
            "<th>תאריך מעקב</th></tr>" + "".join(rows) + "</table>")


def _matches_html(matches, state, csrf_label=""):
    if not matches:
        return "<div class=\"card\">אין התאמות כרגע.</div>"
    blocks = []
    for m in matches:
        reasons = "".join(f"<li>✓ {esc(r)}</li>" for r in m.reasons)
        warnings = "".join(
            f"<li class=\"warn\">! {esc(w)}</li>" for w in m.warnings)
        blocks.append(
            "<div class=\"card\">"
            f"<span class=\"score\">ציון {m.score}/100</span> — "
            f"{esc(m.client.name)} (<span dir=\"ltr\">{esc(m.client.phone)}</span>)"
            f" ↔ {esc(m.property.location)} "
            f"({esc(format_ils(m.property.price))})"
            f"<ul>{reasons}{warnings}</ul>"
            "<details><summary>הודעת WhatsApp מוכנה לשליחה</summary>"
            f"<pre>{esc(whatsapp_message(m))}</pre>"
            "<p class=\"muted\">העתיקו ושלחו בעצמכם — RealtyDesk לא שולח "
            "הודעות אוטומטית.</p></details></div>")
    return "".join(blocks)


def _clients_body(state, csrf):
    clients = state.store.list_clients()
    rows = []
    for c in clients:
        rows.append(
            f"<tr><td>{c.id}</td><td>{esc(c.name)}</td>"
            f"<td dir=\"ltr\">{esc(c.phone)}</td>"
            f"<td>{esc(KIND_LABELS_HE[c.kind])}</td>"
            f"<td>{esc(format_ils(c.budget_max))}</td>"
            f"<td>{esc(', '.join(c.areas))}</td>"
            f"<td>{esc(STATUS_LABELS_HE[c.status])}</td>"
            f"<td>{esc(c.follow_up_date.isoformat() if c.follow_up_date else '—')}</td></tr>")
    status_options = "".join(
        f"<option value=\"{s}\">{STATUS_LABELS_HE[s]}</option>"
        for s in CLIENT_STATUSES)
    form = f"""
<h2>הוספת לקוח</h2><div class="card">
<form method="post" action="/clients">
<input type="hidden" name="csrf_token" value="{esc(csrf)}">
<label>שם<input name="name" required></label>
<label>טלפון<input name="phone" required dir="ltr"></label>
<label>סוג<select name="kind"><option value="buyer">קונה</option>
<option value="renter">שוכר</option></select></label>
<label>תקציב מקסימלי (₪)<input name="budget_max" type="number" min="1" required></label>
<label>אזורים (מופרדים בפסיק)<input name="areas"></label>
<label>חדרים מינימום<input name="rooms_min" type="number" step="0.5" min="0"></label>
<label>חדרים מקסימום<input name="rooms_max" type="number" step="0.5" min="0"></label>
<div>דרישות:<br>{_feature_checkboxes("requirements")}</div>
<label>סטטוס<select name="status">{status_options}</select></label>
<label>תאריך מעקב<input name="follow_up_date" type="date"></label>
<label>הערות<textarea name="notes"></textarea></label>
<button type="submit">הוספה והצגת נכסים מתאימים</button></form></div>"""
    table = ("<table><tr><th>#</th><th>שם</th><th>טלפון</th><th>סוג</th>"
             "<th>תקציב</th><th>אזורים</th><th>סטטוס</th><th>מעקב</th></tr>"
             + "".join(rows) + "</table>") if rows else \
        "<div class=\"card\">אין לקוחות עדיין.</div>"
    return f"<h1>לקוחות ({len(clients)})</h1>{table}{form}"


def _properties_body(state, csrf):
    props = state.store.list_properties()
    rows = []
    for p in props:
        rows.append(
            f"<tr><td>{p.id}</td><td>{esc(p.location)}</td>"
            f"<td>{esc(LISTING_LABELS_HE[p.listing_type])}</td>"
            f"<td>{esc(format_ils(p.price))}</td>"
            f"<td>{esc(format_rooms(p.rooms))}</td><td>{p.floor}</td>"
            f"<td>{esc(p.owner_name)} "
            f"<span dir=\"ltr\">{esc(p.owner_phone)}</span></td>"
            f"<td>{esc(PROPERTY_STATUS_LABELS_HE[p.status])}</td></tr>")
    form = f"""
<h2>הוספת נכס</h2><div class="card">
<form method="post" action="/properties">
<input type="hidden" name="csrf_token" value="{esc(csrf)}">
<label>כתובת<input name="address" required></label>
<label>אזור/שכונה<input name="area"></label>
<label>עיר<input name="city"></label>
<label>סוג<select name="listing_type"><option value="sale">למכירה</option>
<option value="rent">להשכרה</option></select></label>
<label>מחיר (₪)<input name="price" type="number" min="1" required></label>
<label>חדרים<input name="rooms" type="number" step="0.5" min="0.5" required></label>
<label>קומה<input name="floor" type="number" value="0"></label>
<label>קומות בבניין<input name="total_floors" type="number" value="0"></label>
<label>שם בעלים<input name="owner_name"></label>
<label>טלפון בעלים<input name="owner_phone" dir="ltr"></label>
<div>מאפיינים:<br>{_feature_checkboxes("features")}</div>
<label>הערות<textarea name="notes"></textarea></label>
<button type="submit">הוספה והצגת לקוחות מתאימים</button></form></div>"""
    table = ("<table><tr><th>#</th><th>כתובת</th><th>סוג</th><th>מחיר</th>"
             "<th>חדרים</th><th>קומה</th><th>בעלים</th><th>סטטוס</th></tr>"
             + "".join(rows) + "</table>") if rows else \
        "<div class=\"card\">אין נכסים עדיין.</div>"
    return f"<h1>נכסים ({len(props)})</h1>{table}{form}"


def make_server(store, host="127.0.0.1", port=8765, token=""):
    state = _State(store, token, host)

    class Handler(BaseHTTPRequestHandler):
        server_version = "RealtyDesk"
        sys_version = ""

        def log_message(self, *args):
            pass

        # -- helpers -----------------------------------------------------
        def _send(self, code, body, content_type="text/html; charset=utf-8",
                  extra=None):
            payload = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; "
                             "form-action 'self'; base-uri 'none'; "
                             "frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(payload)

        def _host_ok(self):
            host_header = (self.headers.get("Host") or "").strip().lower()
            if host_header.startswith("["):
                name = host_header[1:].split("]")[0]
            else:
                name = host_header.split(":")[0]
            return name in state.allowed_hosts

        def _session_id(self):
            cookie = self.headers.get("Cookie") or ""
            for part in cookie.split(";"):
                part = part.strip()
                if part.startswith("realtydesk_session="):
                    return part.split("=", 1)[1]
            return ""

        def _auth(self):
            """Return (authenticated, csrf_label)."""
            auth = self.headers.get("Authorization") or ""
            if auth.startswith("Bearer "):
                if state.token_ok(auth[7:]):
                    return True, "bearer"
                state.note_failure(self.client_address[0])
                return False, ""
            sid = self._session_id()
            if state.session_ok(sid):
                return True, f"session:{sid}"
            return False, ""

        def _read_form(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                raise ValidationError("request body too large")
            raw = self.rfile.read(length) if length else b""
            parsed = parse_qs(raw.decode("utf-8", "replace"),
                              keep_blank_values=True)
            return {k: v for k, v in parsed.items()}

        @staticmethod
        def _one(form, name, default=""):
            values = form.get(name) or [default]
            return values[0].strip()

        # -- routes ------------------------------------------------------
        def do_GET(self):
            if not self._host_ok():
                return self._send(400, _page("שגיאה", "<p>Host לא מורשה.</p>"))
            path = urlsplit(self.path).path
            authed, label = self._auth()
            if not authed:
                return self._send(401, _login_page(state.csrf_for("login")))
            csrf = state.csrf_for(label)
            try:
                if path == "/":
                    body = _dashboard_body(state)
                elif path == "/clients":
                    body = _clients_body(state, csrf)
                elif path == "/properties":
                    body = _properties_body(state, csrf)
                elif path == "/matches":
                    matches = services.every_match(state.store)
                    body = (f"<h1>כל ההתאמות ({len(matches)})</h1>"
                            + _matches_html(matches, state))
                elif path == "/due":
                    due = services.call_back_list(
                        state.store, include_upcoming=True)
                    body = "<h1>מי להתקשר אליו</h1>" + _due_table(due)
                elif path == "/report":
                    return self._send(
                        200, reports.full_report(state.store),
                        "text/plain; charset=utf-8")
                else:
                    return self._send(
                        404, _page("לא נמצא", "<p>הדף לא נמצא.</p>"))
            except (ValidationError, NotFoundError) as exc:
                return self._send(400, _page("שגיאה",
                                             f"<p>{esc(exc)}</p>"))
            return self._send(200, _page("RealtyDesk", body))

        def do_POST(self):
            if not self._host_ok():
                return self._send(400, _page("שגיאה", "<p>Host לא מורשה.</p>"))
            path = urlsplit(self.path).path
            try:
                form = self._read_form()
            except ValidationError as exc:
                return self._send(413, _page("שגיאה", f"<p>{esc(exc)}</p>"))
            supplied_csrf = self._one(form, "csrf_token")
            if path == "/login":
                if not state.check_csrf("login", supplied_csrf):
                    return self._send(403, _login_page(
                        state.csrf_for("login"), "בקשה לא תקפה, נסו שוב."))
                state.throttle(self.client_address[0])
                if not state.token_ok(self._one(form, "token")):
                    state.note_failure(self.client_address[0])
                    return self._send(401, _login_page(
                        state.csrf_for("login"), "קוד גישה שגוי."))
                state.note_success(self.client_address[0])
                old = self._session_id()
                if old:
                    state.drop_session(old)
                sid = state.new_session()
                return self._send(
                    303, "", extra={
                        "Location": "/",
                        "Set-Cookie": f"realtydesk_session={sid}; HttpOnly; "
                                      "SameSite=Strict; Path=/"})
            authed, label = self._auth()
            if not authed:
                return self._send(401, _login_page(state.csrf_for("login")))
            if not state.check_csrf(label, supplied_csrf):
                return self._send(403, _page(
                    "שגיאה", "<p>אסימון CSRF חסר או שגוי.</p>"))
            if path == "/logout":
                state.drop_session(self._session_id())
                return self._send(303, "", extra={"Location": "/"})
            try:
                if path == "/clients":
                    client = Client(
                        name=self._one(form, "name"),
                        phone=self._one(form, "phone"),
                        kind=self._one(form, "kind", "buyer"),
                        budget_max=self._one(form, "budget_max"),
                        areas=[a.strip() for a in
                               self._one(form, "areas").split(",")
                               if a.strip()],
                        rooms_min=self._one(form, "rooms_min") or 0,
                        rooms_max=self._one(form, "rooms_max") or 0,
                        requirements=form.get("requirements") or [],
                        status=self._one(form, "status", "new"),
                        follow_up_date=self._one(form, "follow_up_date") or None,
                        notes=self._one(form, "notes"))
                    client, matches = services.add_client_with_matches(
                        state.store, client)
                    body = (f"<h1>הלקוח נוסף: {esc(client.name)}</h1>"
                            "<h2>נכסים מתאימים</h2>"
                            + _matches_html(matches, state))
                    return self._send(200, _page("לקוח נוסף", body))
                if path == "/properties":
                    prop = Property(
                        address=self._one(form, "address"),
                        area=self._one(form, "area"),
                        city=self._one(form, "city"),
                        listing_type=self._one(form, "listing_type", "sale"),
                        price=self._one(form, "price"),
                        rooms=self._one(form, "rooms"),
                        floor=self._one(form, "floor") or 0,
                        total_floors=self._one(form, "total_floors") or 0,
                        owner_name=self._one(form, "owner_name"),
                        owner_phone=self._one(form, "owner_phone"),
                        features=form.get("features") or [],
                        notes=self._one(form, "notes"))
                    prop, matches = services.add_property_with_matches(
                        state.store, prop)
                    body = (f"<h1>הנכס נוסף: {esc(prop.location)}</h1>"
                            "<h2>לקוחות מתאימים</h2>"
                            + _matches_html(matches, state))
                    return self._send(200, _page("נכס נוסף", body))
            except (ValidationError, NotFoundError) as exc:
                return self._send(400, _page(
                    "שגיאה", f"<p class=\"warn\">{esc(exc)}</p>"))
            return self._send(404, _page("לא נמצא", "<p>הדף לא נמצא.</p>"))

        def do_PUT(self):
            self._send(405, _page("שגיאה", "<p>Method not allowed.</p>"))

        do_DELETE = do_PUT
        do_PATCH = do_PUT

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.realtydesk_state = state
    return server


def serve(store, host="127.0.0.1", port=8765, token=""):
    server = make_server(store, host=host, port=port, token=token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
