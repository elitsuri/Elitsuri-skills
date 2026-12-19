"""Local Hebrew RTL web UI for ClientBack (standard library only).

Security model (same pattern as the other TITAN local tools):
* An auth token of at least 16 characters is mandatory; the server
  refuses to start without one.
* Auth is ``Authorization: Bearer <token>`` or a session cookie issued
  by ``POST /login`` (token in the form body, never in a URL).
  Comparison uses :func:`hmac.compare_digest`.
* Sessions rotate on login, the cookie is HttpOnly + SameSite=Strict,
  and sessions expire after 12 hours.
* Every POST requires a CSRF token (HMAC under a separate random
  server secret, so a leaked CSRF token is not an oracle for the
  auth token).
* The Host header must be allowlisted (DNS-rebinding protection).
* Bodies are capped, only GET/POST are accepted, all user data is
  HTML-escaped, responses carry CSP/nosniff/frame-deny/no-referrer,
  and request logging is disabled so the token can never reach a log.

ClientBack never sends messages: the UI shows ready-to-copy text and
a "mark as sent" button for after the owner sends it herself.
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

from . import domain
from .domain import format_money
from .errors import ClientBackError
from .services import ClientBackService
from .store import Store

MIN_TOKEN_LEN = 16
SESSION_TTL_SECONDS = 12 * 3600
MAX_BODY_BYTES = 256 * 1024
MAX_SESSIONS = 64

_CSS = """
body{font-family:system-ui,Arial,sans-serif;margin:0;background:#faf6f2;color:#2b2118}
header{background:#7c4a2d;color:#fff;padding:14px 20px}
header a{color:#fff;margin-inline-end:16px;text-decoration:none;font-weight:600}
main{max-width:900px;margin:0 auto;padding:20px}
.card{background:#fff;border:1px solid #e7d9cb;border-radius:12px;padding:16px;margin:12px 0}
.msg{background:#eef7ee;border:1px solid #cfe3cf;border-radius:8px;padding:10px;white-space:pre-wrap}
button{background:#7c4a2d;color:#fff;border:0;border-radius:8px;padding:8px 16px;cursor:pointer}
input,select{padding:8px;border:1px solid #cbb;border-radius:8px;margin:4px}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #eee;padding:8px;text-align:start}
.big{font-size:28px;font-weight:700}.muted{color:#776}
"""


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


class _App:
    def __init__(self, store: Store, token: str, allowed_hosts):
        if not token or len(token) < MIN_TOKEN_LEN:
            raise ClientBackError(
                f"CLIENTBACK_TOKEN must be at least {MIN_TOKEN_LEN} characters; "
                "the web UI refuses to run unauthenticated")
        self.store = store
        self.service = ClientBackService(store)
        self.token = token
        self.allowed_hosts = {h.lower() for h in allowed_hosts}
        self.sessions: dict[str, float] = {}
        self.csrf_secret = secrets.token_bytes(32)
        self.lock = threading.Lock()

    def csrf_for(self, session_id: str) -> str:
        return hmac.new(self.csrf_secret, session_id.encode(),
                        hashlib.sha256).hexdigest()

    def new_session(self) -> str:
        now = time.time()
        self.sessions = {k: v for k, v in self.sessions.items()
                         if v > now - SESSION_TTL_SECONDS}
        while len(self.sessions) >= MAX_SESSIONS:
            self.sessions.pop(next(iter(self.sessions)))
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = now
        return sid

    def valid_session(self, sid: str) -> bool:
        created = self.sessions.get(sid)
        if created is None:
            return False
        if time.time() - created > SESSION_TTL_SECONDS:
            self.sessions.pop(sid, None)
            return False
        return True


def _page(title: str, body: str, csrf: str = "") -> bytes:
    nav = ('<a href="/">לוח בקרה</a><a href="/due">להזמין חזרה היום</a>'
           '<a href="/birthdays">ימי הולדת</a><a href="/clients">לקוחות</a>'
           '<a href="/report">דוחות</a>')
    logout = ""
    if csrf:
        logout = (f'<form method="post" action="/logout" style="display:inline">'
                  f'<input type="hidden" name="csrf_token" value="{csrf}">'
                  f'<button type="submit">יציאה</button></form>')
    doc = (f'<!DOCTYPE html><html lang="he" dir="rtl"><head><meta charset="utf-8">'
           f'<meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<title>{_esc(title)} · ClientBack</title><style>{_CSS}</style></head>'
           f'<body><header><strong>ClientBack</strong> {nav} {logout}</header>'
           f'<main>{body}</main></body></html>')
    return doc.encode("utf-8")


def make_server(store: Store, host: str = "127.0.0.1", port: int = 8000,
                token: str = "", allowed_hosts=()) -> ThreadingHTTPServer:
    hosts = {"localhost", "127.0.0.1", "::1", "[::1]"}
    if host not in ("0.0.0.0", "::", ""):
        hosts.add(host.lower())
    hosts.update(h.lower() for h in allowed_hosts)
    app = _App(store, token, hosts)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # never log (token safety)
            pass

        # ---------------------------------------------------------- helpers
        def _send(self, status: int, body: bytes,
                  content_type: str = "text/html; charset=utf-8",
                  extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; "
                             "form-action 'self'; base-uri 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _host_ok(self) -> bool:
            host_header = (self.headers.get("Host") or "").strip().lower()
            name = host_header.rsplit(":", 1)[0] if not host_header.startswith("[") \
                else host_header.split("]")[0] + "]"
            return name in app.allowed_hosts or host_header in app.allowed_hosts

        def _session_id(self) -> str:
            cookie = self.headers.get("Cookie") or ""
            for part in cookie.split(";"):
                part = part.strip()
                if part.startswith("clientback_session="):
                    return part.split("=", 1)[1]
            return ""

        def _auth(self) -> tuple[bool, str]:
            """Return (authenticated, csrf_identity)."""
            auth = self.headers.get("Authorization") or ""
            if auth.startswith("Bearer "):
                supplied = auth[7:].strip()
                if hmac.compare_digest(supplied.encode(), app.token.encode()):
                    return True, "bearer"
                return False, ""
            sid = self._session_id()
            if sid and app.valid_session(sid):
                return True, sid
            return False, ""

        def _form(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                raise ClientBackError("request body too large")
            raw = self.rfile.read(length) if length else b""
            parsed = parse_qs(raw.decode("utf-8", "replace"))
            return {k: v[0] for k, v in parsed.items()}

        def _csrf_ok(self, form: dict, identity: str) -> bool:
            supplied = form.get("csrf_token", "")
            return bool(supplied) and hmac.compare_digest(
                supplied, app.csrf_for(identity))

        # ---------------------------------------------------------- routing
        def do_GET(self):
            with app.lock:
                self._handle_get()

        def do_POST(self):
            with app.lock:
                self._handle_post()

        def _handle_get(self):
            if not self._host_ok():
                return self._send(403, _page("אסור", "<p>Host not allowed.</p>"))
            path = urlsplit(self.path).path
            query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            if path == "/login":
                body = ('<div class="card"><h1>כניסה ל-ClientBack</h1>'
                        '<form method="post" action="/login">'
                        f'<input type="hidden" name="csrf_token" value="{app.csrf_for("login")}">'
                        '<label>טוקן גישה <input type="password" name="token" required></label>'
                        '<button type="submit">כניסה</button></form></div>')
                return self._send(200, _page("כניסה", body))
            authed, identity = self._auth()
            if not authed:
                return self._send(302, b"", extra={"Location": "/login"})
            csrf = app.csrf_for(identity)
            today = date.today()
            svc = app.service
            try:
                if path == "/":
                    d = svc.dashboard(today)
                    body = (
                        '<h1>לוח בקרה</h1><div class="card">'
                        f'<p>להזמין חזרה היום: <span class="big">{d["due_today"]}</span></p>'
                        f'<p>ימי הולדת השבוע: <span class="big">{d["birthdays_this_week"]}</span></p>'
                        f'<p>לקוחות: {d["clients"]} · ביקורים: {d["visits"]} · '
                        f'הודעות שנשלחו: {d["messages_sent"]} · '
                        f'חזרו אחרי הודעה: {d["clients_returned"]} ({d["return_rate"]:.0%})</p>'
                        f'<p>הכנסות החודש: {format_money(d["revenue_this_month_cents"])} '
                        f'({d["visits_this_month"]} ביקורים)</p></div>'
                        '<p><a href="/due">לרשימת ההזמנות של היום ←</a></p>')
                elif path == "/due":
                    entries = svc.due_list(today)
                    cards = []
                    for e in entries:
                        cards.append(
                            f'<div class="card"><h2>{_esc(e.client.name)}</h2>'
                            f'<p class="muted">{_esc(e.client.phone)} · בדרך כלל כל '
                            f'{e.rhythm.interval_days} ימים · ביקור אחרון {e.rhythm.last_day} · '
                            f'איחור של {e.rhythm.overdue_days} ימים</p>'
                            f'<div class="msg">{_esc(e.message)}</div>'
                            '<p class="muted">העתיקי את ההודעה לוואטסאפ, שלחי בעצמך, '
                            'ואז סמני שנשלחה:</p>'
                            '<form method="post" action="/mark-sent">'
                            f'<input type="hidden" name="csrf_token" value="{csrf}">'
                            f'<input type="hidden" name="client_id" value="{e.client.id}">'
                            '<input type="hidden" name="kind" value="winback">'
                            '<button type="submit">סימון כנשלחה ✓</button></form></div>')
                    body = "<h1>מי להזמין חזרה היום?</h1>" + (
                        "".join(cards) or '<div class="card">אין אף אחת להזמין היום 🎉</div>')
                elif path == "/birthdays":
                    entries = svc.birthdays(today, 7)
                    cards = []
                    for e in entries:
                        sent = " · כבר בורכה ✓" if e.already_messaged else ""
                        cards.append(
                            f'<div class="card"><h2>{_esc(e.client.name)}</h2>'
                            f'<p class="muted">{e.info.day} · בעוד {e.info.days_until} ימים · '
                            f'חוגגת {e.info.turning_age}{sent}</p>'
                            f'<div class="msg">{_esc(e.message)}</div>'
                            '<form method="post" action="/mark-sent">'
                            f'<input type="hidden" name="csrf_token" value="{csrf}">'
                            f'<input type="hidden" name="client_id" value="{e.client.id}">'
                            '<input type="hidden" name="kind" value="birthday">'
                            '<button type="submit">סימון כנשלחה ✓</button></form></div>')
                    body = "<h1>ימי הולדת השבוע</h1>" + (
                        "".join(cards) or '<div class="card">אין ימי הולדת השבוע.</div>')
                elif path == "/clients":
                    rows = []
                    visits = app.store.visits_by_client()
                    for c in app.store.list_clients(query.get("q", "")):
                        r = domain.rhythm(c.id, visits.get(c.id, []), today)
                        rows.append(
                            f'<tr><td><a href="/client?id={c.id}">{_esc(c.name)}</a></td>'
                            f'<td>{_esc(c.phone)}</td><td>{c.birthday or "-"}</td>'
                            f'<td>{r.visit_count}</td>'
                            f'<td>{r.interval_days or "-"}</td><td>{r.last_day or "-"}</td>'
                            f'<td>{_esc(r.status)}</td></tr>')
                    body = ('<h1>לקוחות</h1><div class="card"><h2>לקוחה חדשה</h2>'
                            '<form method="post" action="/add-client">'
                            f'<input type="hidden" name="csrf_token" value="{csrf}">'
                            '<input name="name" placeholder="שם" required>'
                            '<input name="phone" placeholder="טלפון">'
                            '<label>יום הולדת <input type="date" name="birthday"></label>'
                            '<button type="submit">הוספה</button></form></div>'
                            '<div class="card"><table><tr><th>שם</th><th>טלפון</th>'
                            '<th>יום הולדת</th><th>ביקורים</th><th>כל כמה ימים</th>'
                            '<th>ביקור אחרון</th><th>מצב</th></tr>'
                            + "".join(rows) + "</table></div>")
                elif path == "/client":
                    client = app.store.get_client(int(query.get("id", "0")))
                    r = svc.client_rhythm(client.id, today)
                    visit_rows = "".join(
                        f"<tr><td>{v.day}</td><td>{_esc(v.treatment)}</td>"
                        f"<td>{format_money(v.amount_cents)}</td></tr>"
                        for v in app.store.list_visits(client.id))
                    body = (f'<h1>{_esc(client.name)}</h1><div class="card">'
                            f'<p>{_esc(client.phone)} · יום הולדת: {client.birthday or "-"}</p>'
                            f'<p>ביקורים: {r.visit_count} · קצב רגיל: כל '
                            f'{r.interval_days or "-"} ימים · צפויה: {r.expected_day or "-"} · '
                            f'מצב: {_esc(r.status)}</p>'
                            '<h2>ביקור חדש</h2><form method="post" action="/add-visit">'
                            f'<input type="hidden" name="csrf_token" value="{csrf}">'
                            f'<input type="hidden" name="client_id" value="{client.id}">'
                            '<input name="treatment" placeholder="טיפול" required>'
                            '<input name="amount" placeholder="סכום" required>'
                            '<input type="date" name="day">'
                            '<button type="submit">רישום ביקור</button></form></div>'
                            f'<div class="card"><table>{visit_rows}</table></div>')
                elif path == "/report":
                    loyal = "".join(
                        f"<tr><td>{_esc(e.client.name)}</td><td>{e.visit_count}</td>"
                        f"<td>{format_money(e.total_cents)}</td><td>{e.last_day}</td></tr>"
                        for e in svc.most_loyal(10))
                    revenue = "".join(
                        f"<tr><td>{_esc(e.treatment)}</td><td>{e.visit_count}</td>"
                        f"<td>{format_money(e.total_cents)}</td>"
                        f"<td>{format_money(e.average_cents)}</td></tr>"
                        for e in svc.revenue_by_treatment(today.year, today.month))
                    stats = svc.return_stats()
                    body = ('<h1>דוחות</h1><div class="card"><h2>הלקוחות הנאמנות ביותר</h2>'
                            f'<table>{loyal}</table></div>'
                            '<div class="card"><h2>הכנסות לפי טיפול החודש</h2>'
                            f'<table>{revenue}</table></div>'
                            '<div class="card"><h2>תוצאות הזמנות חזרה</h2>'
                            f'<p>{stats.messages_sent} הודעות ל-{stats.clients_messaged} לקוחות, '
                            f'{stats.clients_returned} חזרו ({stats.return_rate:.0%})</p></div>')
                else:
                    return self._send(404, _page("לא נמצא", "<p>הדף לא נמצא.</p>", csrf))
            except (ClientBackError, ValueError) as exc:
                return self._send(400, _page("שגיאה", f"<p>{_esc(exc)}</p>", csrf))
            return self._send(200, _page("ClientBack", body, csrf))

        def _handle_post(self):
            if not self._host_ok():
                return self._send(403, _page("אסור", "<p>Host not allowed.</p>"))
            path = urlsplit(self.path).path
            try:
                form = self._form()
            except ClientBackError as exc:
                return self._send(413, _page("שגיאה", f"<p>{_esc(exc)}</p>"))
            if path == "/login":
                if not self._csrf_ok(form, "login"):
                    return self._send(403, _page("אסור", "<p>CSRF check failed.</p>"))
                supplied = form.get("token", "")
                if not hmac.compare_digest(supplied.encode(), app.token.encode()):
                    return self._send(401, _page("כניסה", "<p>טוקן שגוי.</p>"))
                sid = app.new_session()
                cookie = (f"clientback_session={sid}; HttpOnly; SameSite=Strict; "
                          f"Path=/; Max-Age={SESSION_TTL_SECONDS}")
                return self._send(302, b"", extra={"Location": "/",
                                                   "Set-Cookie": cookie})
            authed, identity = self._auth()
            if not authed:
                return self._send(302, b"", extra={"Location": "/login"})
            if not self._csrf_ok(form, identity):
                return self._send(403, _page("אסור", "<p>CSRF check failed.</p>"))
            svc = app.service
            try:
                if path == "/logout":
                    app.sessions.pop(self._session_id(), None)
                    return self._send(302, b"", extra={
                        "Location": "/login",
                        "Set-Cookie": "clientback_session=; HttpOnly; SameSite=Strict; "
                                      "Path=/; Max-Age=0"})
                if path == "/add-client":
                    birthday = (domain.parse_date(form["birthday"], "birthday")
                                if form.get("birthday") else None)
                    svc.add_client(form.get("name", ""), form.get("phone", ""), birthday)
                    return self._send(302, b"", extra={"Location": "/clients"})
                if path == "/add-visit":
                    day = (domain.parse_date(form["day"], "day")
                           if form.get("day") else date.today())
                    svc.add_visit(int(form["client_id"]), day,
                                  form.get("treatment", ""),
                                  domain.parse_amount_cents(form.get("amount", "")))
                    return self._send(302, b"", extra={
                        "Location": f"/client?id={int(form['client_id'])}"})
                if path == "/mark-sent":
                    kind = form.get("kind", "winback")
                    svc.mark_sent(int(form["client_id"]), kind, date.today())
                    target = "/birthdays" if kind == "birthday" else "/due"
                    return self._send(302, b"", extra={"Location": target})
                return self._send(404, _page("לא נמצא", "<p>הדף לא נמצא.</p>"))
            except (ClientBackError, ValueError, KeyError) as exc:
                return self._send(400, _page("שגיאה", f"<p>{_esc(exc)}</p>",
                                             app.csrf_for(identity)))

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def serve(store: Store, host: str = "127.0.0.1", port: int = 8000,
          token: str = "", allowed_hosts=()) -> None:
    server = make_server(store, host, port, token, allowed_hosts)
    print(f"ClientBack web UI on http://{host}:{port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
