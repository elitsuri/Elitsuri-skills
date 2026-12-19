"""Local Hebrew RTL web UI for TimeDesk (standard library only).

Security model (same pattern as the sibling TITAN products):
* An auth token of at least 16 characters is mandatory; the server
  refuses to start without one. It comes from the environment
  (``TIMEDESK_TOKEN``) and is never accepted as a CLI argument, never
  placed in a URL, and never logged.
* Authentication is ``Authorization: Bearer <token>`` or a session
  cookie issued by ``POST /login`` (token in the form body). Token
  comparison uses :func:`hmac.compare_digest`. Sessions rotate on
  login, expire after 12 hours, and the cookie is HttpOnly +
  SameSite=Strict.
* Every POST requires a CSRF token: an HMAC, under a separate random
  server secret, of the session id (or a fixed label for Bearer auth).
* The Host header must be on an allowlist (loopback by default),
  blocking DNS-rebinding. Binding a wildcard does not widen it.
* Failed logins are throttled per client IP with exponential delay.
* Bodies are capped at 256 KiB, only GET/POST are accepted, all user
  data is HTML-escaped, and responses carry a restrictive CSP,
  nosniff, frame-deny, and no-referrer headers. Request logging is off.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import secrets
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, quote, urlsplit

from .domain import format_duration, format_hours, format_money
from .errors import AuthError, TimeDeskError, ValidationError
from .reports import monthly_report, render_report_html
from .services import TimeDeskService
from .store import Store

__all__ = ["make_server", "serve", "MIN_TOKEN_LENGTH", "MAX_BODY_BYTES"]

MIN_TOKEN_LENGTH = 16
MAX_BODY_BYTES = 256 * 1024
SESSION_TTL_SECONDS = 12 * 60 * 60
MAX_SESSIONS = 1000
LOGIN_MAX_FAILURES = 5
LOGIN_DELAY_BASE_SECONDS = 0.1
LOGIN_DELAY_MAX_SECONDS = 2.0
_SESSION_COOKIE = "td_session"
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}

_MESSAGES = {
    "started": "הטיימר הופעל.",
    "stopped": "הטיימר נעצר והרישום נשמר.",
    "discarded": "הטיימר בוטל בלי לשמור רישום.",
    "client_added": "הלקוח נוסף.",
    "project_added": "הפרויקט נוסף.",
    "entry_added": "הרישום נוסף.",
    "entry_deleted": "הרישום נמחק.",
    "marked_billed": "הרישומים סומנו כחויבו.",
    "seeded": "נתוני הדוגמה נטענו.",
}


def _e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _validate_token(token) -> bytes:
    if not isinstance(token, str) or len(token) < MIN_TOKEN_LENGTH:
        raise AuthError(
            f"a token of at least {MIN_TOKEN_LENGTH} characters is required"
        )
    if len(token) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in token):
        raise AuthError("token contains invalid characters")
    return token.encode("utf-8")


def _normalize_host(host: str) -> Optional[str]:
    host = (host or "").strip().lower()
    if not host:
        return None
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return None
        return host[1:end]
    return host.split(":")[0]


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, service, token_bytes,
                 allowed_hosts, secure_cookies=False):
        super().__init__(address, handler)
        self.service = service
        self.token_bytes = token_bytes
        self.allowed_hosts = allowed_hosts
        self.secure_cookies = secure_cookies
        self.csrf_secret = secrets.token_bytes(32)
        self._sessions: dict[str, float] = {}
        self._sessions_lock = threading.Lock()
        self._failures: dict[str, tuple[int, float]] = {}
        self._failures_lock = threading.Lock()

    # sessions -----------------------------------------------------------
    def new_session(self) -> str:
        session_id = secrets.token_urlsafe(32)
        now = time.time()
        with self._sessions_lock:
            expired = [k for k, exp in self._sessions.items() if exp <= now]
            for key in expired:
                del self._sessions[key]
            while len(self._sessions) >= MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
            self._sessions[session_id] = now + SESSION_TTL_SECONDS
        return session_id

    def session_valid(self, session_id: Optional[str]) -> bool:
        if not session_id:
            return False
        with self._sessions_lock:
            expiry = self._sessions.get(session_id)
            if expiry is None:
                return False
            if expiry <= time.time():
                del self._sessions[session_id]
                return False
            return True

    def drop_session(self, session_id: Optional[str]) -> None:
        if session_id:
            with self._sessions_lock:
                self._sessions.pop(session_id, None)

    # login throttling -----------------------------------------------------
    def login_delay(self, ip: str) -> float:
        with self._failures_lock:
            count, _ = self._failures.get(ip, (0, 0.0))
        if count < LOGIN_MAX_FAILURES:
            return 0.0
        return min(
            LOGIN_DELAY_BASE_SECONDS * (2 ** (count - LOGIN_MAX_FAILURES)),
            LOGIN_DELAY_MAX_SECONDS,
        )

    def record_failure(self, ip: str) -> None:
        with self._failures_lock:
            count, _ = self._failures.get(ip, (0, 0.0))
            if len(self._failures) > 10000:
                self._failures.clear()
            self._failures[ip] = (count + 1, time.time())

    def record_success(self, ip: str) -> None:
        with self._failures_lock:
            self._failures.pop(ip, None)


_CSS = """
body{font-family:Arial,Helvetica,sans-serif;margin:0;background:#f6f7f9;color:#16202a}
header{background:#14406b;color:#fff;padding:.8rem 1.2rem;display:flex;gap:1rem;
align-items:center;flex-wrap:wrap}header b{font-size:1.15rem}
header a{color:#cfe4ff;text-decoration:none}main{max-width:980px;margin:1rem auto;
padding:0 1rem 3rem}.card{background:#fff;border:1px solid #dde3ea;border-radius:10px;
padding:1rem 1.2rem;margin:1rem 0}table{border-collapse:collapse;width:100%}
th,td{border-bottom:1px solid #e4e9ef;padding:.45rem .5rem;text-align:right}
input,select{padding:.45rem;border:1px solid #b9c4d0;border-radius:6px;margin:.2rem}
button{background:#14406b;color:#fff;border:0;border-radius:6px;padding:.5rem 1rem;
cursor:pointer}button.danger{background:#a12622}button.ghost{background:#5a6b7a}
.alert{background:#fff3cd;border:1px solid #e3c878;border-radius:8px;padding:.7rem 1rem;
margin:.6rem 0}.ok{background:#e2f2e4;border:1px solid #9ccc9f;border-radius:8px;
padding:.7rem 1rem;margin:.6rem 0}.err{background:#fbe3e1;border:1px solid #e0a49f;
border-radius:8px;padding:.7rem 1rem;margin:.6rem 0}
.big{font-size:2rem;font-weight:bold;font-variant-numeric:tabular-nums}
.grid{display:flex;gap:1rem;flex-wrap:wrap}.grid .card{flex:1;min-width:180px}
.muted{color:#5a6b7a}
"""


def _page(title: str, body: str) -> bytes:
    doc = f"""<!DOCTYPE html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)} - TimeDesk</title><style>{_CSS}</style></head>
<body>{body}</body></html>"""
    return doc.encode("utf-8")


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"

    # -- plumbing ---------------------------------------------------------
    def log_message(self, *args):  # never log (token hygiene)
        pass

    def _send(self, status: int, body: bytes,
              content_type: str = "text/html; charset=utf-8",
              extra_headers: Optional[dict] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _redirect(self, location: str, extra: Optional[dict] = None) -> None:
        headers = {"Location": location}
        headers.update(extra or {})
        self._send(303, b"", extra_headers=headers)

    def _error_page(self, status: int, message: str) -> None:
        body = _page("שגיאה", f'<main><div class="err">{_e(message)}</div>'
                              '<p><a href="/">חזרה לדף הראשי</a></p></main>')
        self._send(status, body)

    # -- auth ---------------------------------------------------------------
    def _session_id(self) -> Optional[str]:
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == _SESSION_COOKIE and value:
                return value
        return None

    def _csrf_token(self, label: str) -> str:
        return hmac.new(self.server.csrf_secret, label.encode(),
                        hashlib.sha256).hexdigest()

    def _csrf_field(self, label: str) -> str:
        return (f'<input type="hidden" name="csrf_token" '
                f'value="{_e(self._csrf_token(label))}">')

    def _csrf_ok(self, label: str, form: dict) -> bool:
        supplied = (form.get("csrf_token") or "").encode("utf-8", "replace")
        return bool(label) and hmac.compare_digest(
            supplied, self._csrf_token(label).encode()
        )

    def _cookie_header(self, session_id: str, clear: bool = False) -> str:
        cookie = (f"{_SESSION_COOKIE}={session_id}; Path=/; HttpOnly; "
                  f"SameSite=Strict; Max-Age={0 if clear else SESSION_TTL_SECONDS}")
        if self.server.secure_cookies:
            cookie += "; Secure"
        return cookie

    def _authenticate(self) -> Optional[str]:
        """Return the CSRF label when authenticated, else None."""
        auth = self.headers.get("Authorization") or ""
        if auth.startswith("Bearer "):
            supplied = auth[7:].encode("utf-8", "replace")
            if hmac.compare_digest(supplied, self.server.token_bytes):
                self.server.record_success(self.client_address[0])
                return "bearer"
            self.server.record_failure(self.client_address[0])
            return None
        session_id = self._session_id()
        if self.server.session_valid(session_id):
            return session_id
        return None

    def _host_ok(self) -> bool:
        host = _normalize_host(self.headers.get("Host") or "")
        return host is not None and host in self.server.allowed_hosts

    # -- request entry points ----------------------------------------------
    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._send(405, b"method not allowed", "text/plain")

    do_DELETE = do_PUT
    do_PATCH = do_PUT

    def _read_form(self) -> Optional[dict]:
        length = self.headers.get("Content-Length")
        try:
            size = int(length) if length is not None else 0
        except ValueError:
            self._error_page(400, "בקשה לא תקינה.")
            return None
        if size < 0 or size > MAX_BODY_BYTES:
            self._error_page(413, "הבקשה גדולה מדי.")
            return None
        raw = self.rfile.read(size) if size else b""
        parsed = parse_qs(raw.decode("utf-8", "replace"),
                          keep_blank_values=True)
        return {k: v[0] for k, v in parsed.items()}

    def _handle(self) -> None:
        try:
            if not self._host_ok():
                self._error_page(403, "מארח לא מורשה.")
                return
            split = urlsplit(self.path)
            path = split.path
            query = {k: v[0] for k, v in parse_qs(split.query).items()}
            if path == "/login":
                self._login()
                return
            label = self._authenticate()
            if label is None:
                if self.command == "GET":
                    self._redirect("/login")
                else:
                    self._error_page(401, "נדרשת התחברות.")
                return
            if self.command == "POST":
                form = self._read_form()
                if form is None:
                    return
                if not self._csrf_ok(label, form):
                    self._error_page(403, "אסימון CSRF חסר או שגוי.")
                    return
                self._post(path, form, label)
            else:
                self._get(path, query, label)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            try:
                self._error_page(500, "שגיאה פנימית.")
            except Exception:
                pass

    def _login(self) -> None:
        if self.command == "GET":
            # Anonymous pre-login session solely to bind the CSRF token;
            # it is discarded and rotated on successful login.
            anon = self.server.new_session()
            body = _page("התחברות", f"""
<main><div class="card"><h1>TimeDesk</h1>
<p class="muted">הזן את אסימון הגישה.</p>
<form method="post" action="/login">{self._csrf_field(anon)}
<label>אסימון גישה <input type="password" name="token" required
autocomplete="current-password"></label>
<button type="submit">התחברות</button></form></div></main>""")
            self._send(200, body,
                       extra_headers={"Set-Cookie": self._cookie_header(anon)})
            return
        form = self._read_form()
        if form is None:
            return
        session_id = self._session_id()
        if not self._csrf_ok(session_id or "", form):
            self._error_page(403, "אסימון CSRF חסר או שגוי.")
            return
        delay = self.server.login_delay(self.client_address[0])
        if delay:
            time.sleep(delay)
        supplied = (form.get("token") or "").encode("utf-8", "replace")
        if not hmac.compare_digest(supplied, self.server.token_bytes):
            self.server.record_failure(self.client_address[0])
            self._error_page(401, "אסימון גישה שגוי.")
            return
        self.server.record_success(self.client_address[0])
        self.server.drop_session(session_id)
        new_session = self.server.new_session()
        self._redirect("/", {"Set-Cookie": self._cookie_header(new_session)})

    # -- pages ---------------------------------------------------------------
    def _layout(self, title: str, label: str, content: str,
                query: Optional[dict] = None) -> bytes:
        notice = ""
        code = (query or {}).get("msg", "")
        if code in _MESSAGES:
            notice = f'<div class="ok">{_e(_MESSAGES[code])}</div>'
        error = (query or {}).get("err", "")
        if error:
            notice += f'<div class="err">{_e(error[:300])}</div>'
        body = f"""
<header><b>TimeDesk</b>
<a href="/">לוח בקרה</a><a href="/clients">לקוחות</a>
<a href="/projects">פרויקטים</a><a href="/entries">רישומים</a>
<a href="/report">דוח חודשי</a>
<form method="post" action="/logout" style="margin-inline-start:auto">
{self._csrf_field(label)}<button class="ghost" type="submit">יציאה</button>
</form></header>
<main>{notice}{content}</main>"""
        return _page(title, body)

    def _get(self, path: str, query: dict, label: str) -> None:
        service = self.server.service
        if path == "/":
            self._send(200, self._dashboard_page(query, label))
        elif path == "/clients":
            rows = "".join(
                f"<tr><td>{c['id']}</td><td>{_e(c['name'])}</td>"
                f"<td>{_e(c['email'] or '')}</td></tr>"
                for c in service.list_clients(include_archived=True)
            ) or '<tr><td colspan="3">אין לקוחות עדיין</td></tr>'
            content = f"""
<div class="card"><h1>לקוחות</h1>
<table><tr><th>#</th><th>שם</th><th>דוא"ל</th></tr>{rows}</table></div>
<div class="card"><h2>לקוח חדש</h2>
<form method="post" action="/clients">{self._csrf_field(label)}
<input name="name" placeholder="שם הלקוח" required>
<input name="email" placeholder="דוא&quot;ל (לא חובה)">
<button type="submit">הוספה</button></form></div>"""
            self._send(200, self._layout("לקוחות", label, content, query))
        elif path == "/projects":
            clients = service.list_clients()
            options = "".join(
                f'<option value="{c["id"]}">{_e(c["name"])}</option>'
                for c in clients
            )
            rows = "".join(
                f"<tr><td>{p['id']}</td><td>{_e(p['client_name'])}</td>"
                f"<td>{_e(p['name'])}</td><td>{_e(format_money(p['hourly_rate']))}</td>"
                f"<td>{p['rounding_minutes']}</td></tr>"
                for p in service.list_projects(include_archived=True)
            ) or '<tr><td colspan="5">אין פרויקטים עדיין</td></tr>'
            content = f"""
<div class="card"><h1>פרויקטים</h1>
<table><tr><th>#</th><th>לקוח</th><th>פרויקט</th><th>תעריף לשעה</th>
<th>עיגול (דק')</th></tr>{rows}</table></div>
<div class="card"><h2>פרויקט חדש</h2>
<form method="post" action="/projects">{self._csrf_field(label)}
<select name="client_id" required>{options}</select>
<input name="name" placeholder="שם הפרויקט" required>
<input name="hourly_rate" placeholder="תעריף לשעה" required inputmode="decimal">
<select name="rounding_minutes">
<option value="0">ללא עיגול</option><option value="6">6 דקות</option>
<option value="15">15 דקות</option><option value="30">30 דקות</option>
</select>
<button type="submit">הוספה</button></form></div>"""
            self._send(200, self._layout("פרויקטים", label, content, query))
        elif path == "/entries":
            entries = service.list_entries(limit=200)
            entries = list(reversed(entries))
            rows = []
            for e in entries:
                rows.append(
                    f"<tr><td>{_e(e['entry_date'])}</td>"
                    f"<td>{_e(e['client_name'])}</td>"
                    f"<td>{_e(e['project_name'])}</td>"
                    f"<td>{_e(e['description'])}</td>"
                    f"<td>{_e(format_hours(e['billable_seconds']))}</td>"
                    f"<td>{_e(format_money(e['amount']))}</td>"
                    f"<td>{'חויב' if e['billed'] else 'פתוח'}</td>"
                    f'<td><form method="post" action="/entries/delete">'
                    f"{self._csrf_field(label)}"
                    f'<input type="hidden" name="entry_id" value="{e["id"]}">'
                    f'<button class="danger" type="submit">מחיקה</button>'
                    f"</form></td></tr>"
                )
            options = "".join(
                f'<option value="{p["id"]}">{_e(p["client_name"])} / '
                f'{_e(p["name"])}</option>'
                for p in service.list_projects()
            )
            today = datetime.now().date().isoformat()
            content = f"""
<div class="card"><h1>רישומי זמן</h1>
<table><tr><th>תאריך</th><th>לקוח</th><th>פרויקט</th><th>תיאור</th>
<th>שעות</th><th>סכום</th><th>סטטוס</th><th></th></tr>
{''.join(rows) or '<tr><td colspan="8">אין רישומים</td></tr>'}</table></div>
<div class="card"><h2>רישום ידני</h2>
<form method="post" action="/entries">{self._csrf_field(label)}
<select name="project_id" required>{options}</select>
<input type="date" name="date" value="{today}" required>
<input type="time" name="start_time" value="09:00">
<input name="duration_minutes" placeholder="משך בדקות" required inputmode="decimal">
<input name="description" placeholder="תיאור העבודה">
<label><input type="checkbox" name="billable" value="1" checked> לחיוב</label>
<button type="submit">הוספה</button></form></div>"""
            self._send(200, self._layout("רישומים", label, content, query))
        elif path == "/report":
            self._report_page(query, label)
        else:
            self._error_page(404, "הדף לא נמצא.")

    def _dashboard_page(self, query: dict, label: str) -> bytes:
        service = self.server.service
        dash = service.dashboard()
        alerts_html = "".join(
            f'<div class="alert">{_e(a.message_he)}</div>'
            for a in dash["alerts"]
        )
        timer = dash["timer"]
        if timer["running"]:
            t = timer["timer"]
            started_epoch = int(
                datetime.fromisoformat(t["started_at"]).timestamp()
            )
            timer_html = f"""
<div class="card"><h2>טיימר רץ</h2>
<p>{_e(t['client_name'])} / {_e(t['project_name'])}
{f" - {_e(t['description'])}" if t['description'] else ''}</p>
<p class="big" id="elapsed" data-started="{started_epoch}">
{_e(timer['elapsed'])}</p>
<form method="post" action="/timer/stop" style="display:inline">
{self._csrf_field(label)}<button type="submit">עצירה ושמירה</button></form>
<form method="post" action="/timer/discard" style="display:inline">
{self._csrf_field(label)}
<button class="danger" type="submit">ביטול בלי שמירה</button></form>
<script>
var el=document.getElementById('elapsed');
var start=parseInt(el.getAttribute('data-started'),10);
function tick(){{var s=Math.max(0,Math.floor(Date.now()/1000)-start);
var h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;
el.textContent=h+':'+String(m).padStart(2,'0')+':'+String(x).padStart(2,'0');}}
tick();setInterval(tick,1000);
</script></div>"""
        else:
            options = "".join(
                f'<option value="{p["id"]}">{_e(p["client_name"])} / '
                f'{_e(p["name"])} ({_e(format_money(p["hourly_rate"]))}/שעה)</option>'
                for p in service.list_projects()
            )
            timer_html = f"""
<div class="card"><h2>הפעלת טיימר</h2>
<form method="post" action="/timer/start">{self._csrf_field(label)}
<select name="project_id" required>{options}</select>
<input name="description" placeholder="מה עושים?">
<button type="submit">התחלה</button></form>
<form method="post" action="/seed-demo" style="margin-top:.6rem">
{self._csrf_field(label)}
<button class="ghost" type="submit">טעינת נתוני דוגמה</button></form>
</div>"""

        def stat(title, totals):
            return (f'<div class="card"><h3>{title}</h3>'
                    f'<p class="big">{totals["hours"]:.2f}</p>'
                    f'<p class="muted">שעות לחיוב · '
                    f'{_e(format_money(totals["amount"]))}</p></div>')

        content = f"""
<h1>לוח בקרה</h1>{alerts_html}{timer_html}
<div class="grid">
{stat('היום', dash['today'])}
{stat('השבוע', dash['week'])}
{stat('החודש', dash['month_totals'])}
<div class="card"><h3>טרם חויב</h3>
<p class="big">{_e(format_money(dash['unbilled']['amount']))}</p>
<p class="muted">{dash['unbilled']['entries']} רישומים פתוחים ·
{dash['unbilled']['hours']:.2f} שעות</p></div>
</div>"""
        return self._layout("לוח בקרה", label, content, query)

    def _report_page(self, query: dict, label: str) -> None:
        service = self.server.service
        clients = service.list_clients(include_archived=True)
        month = query.get("month") or datetime.now().strftime("%Y-%m")
        client_id = query.get("client_id") or (
            str(clients[0]["id"]) if clients else ""
        )
        options = "".join(
            f'<option value="{c["id"]}"'
            f'{" selected" if str(c["id"]) == client_id else ""}>'
            f'{_e(c["name"])}</option>'
            for c in clients
        )
        content = f"""
<div class="card"><h1>דוח חודשי ללקוח</h1>
<form method="get" action="/report">
<select name="client_id" required>{options}</select>
<input type="month" name="month" value="{_e(month)}" required>
<button type="submit">הצגה</button></form></div>"""
        if client_id:
            try:
                report = monthly_report(service, int(client_id), month)
            except (TimeDeskError, ValueError) as exc:
                content += f'<div class="err">{_e(exc)}</div>'
                self._send(200, self._layout("דוח חודשי", label, content, query))
                return
            if query.get("print") == "1":
                self._send(200, render_report_html(report).encode("utf-8"))
                return
            rows = "".join(
                f"<tr><td>{_e(e['entry_date'])}</td>"
                f"<td>{_e(e['project_name'])}</td>"
                f"<td>{_e(e['description'])}</td>"
                f"<td>{_e(format_hours(e['billable_seconds']))}</td>"
                f"<td>{_e(format_money(e['amount']))}</td></tr>"
                for e in report["entries"]
            ) or '<tr><td colspan="5">אין רישומים בחודש זה</td></tr>'
            content += f"""
<div class="card"><h2>{_e(report['client']['name'])} - {_e(month)}</h2>
<table><tr><th>תאריך</th><th>פרויקט</th><th>תיאור</th><th>שעות</th>
<th>סכום</th></tr>{rows}</table>
<p>סך שעות לחיוב: {report['total_hours']:.2f}
({ _e(format_duration(report['billable_seconds'])) })</p>
<p>סכום לפני מע"מ: {_e(format_money(report['subtotal']))}</p>
<p>מע"מ 18%: {_e(format_money(report['vat']))}</p>
<p><b>סך הכול כולל מע"מ: {_e(format_money(report['total']))}</b></p>
<p><a href="/report?client_id={report['client']['id']}&amp;month={_e(month)}&amp;print=1">
גרסת הדפסה / PDF</a></p>
<form method="post" action="/report/mark-billed">{self._csrf_field(label)}
<input type="hidden" name="client_id" value="{report['client']['id']}">
<input type="hidden" name="month" value="{_e(month)}">
<button type="submit">סימון כל החודש כחויב</button></form></div>"""
        self._send(200, self._layout("דוח חודשי", label, content, query))

    # -- actions ---------------------------------------------------------------
    def _post(self, path: str, form: dict, label: str) -> None:
        service = self.server.service
        try:
            if path == "/logout":
                self.server.drop_session(self._session_id())
                self._redirect("/login",
                               {"Set-Cookie": self._cookie_header("", True)})
                return
            elif path == "/timer/start":
                service.start_timer(int(form.get("project_id") or 0),
                                    form.get("description", ""))
                target = "/?msg=started"
            elif path == "/timer/stop":
                service.stop_timer()
                target = "/?msg=stopped"
            elif path == "/timer/discard":
                service.discard_timer()
                target = "/?msg=discarded"
            elif path == "/seed-demo":
                service.seed_demo()
                target = "/?msg=seeded"
            elif path == "/clients":
                service.add_client(form.get("name", ""),
                                   form.get("email") or None)
                target = "/clients?msg=client_added"
            elif path == "/projects":
                service.add_project(
                    int(form.get("client_id") or 0), form.get("name", ""),
                    form.get("hourly_rate", ""),
                    form.get("rounding_minutes") or 0,
                )
                target = "/projects?msg=project_added"
            elif path == "/entries":
                service.add_entry(
                    int(form.get("project_id") or 0),
                    description=form.get("description", ""),
                    date=form.get("date") or None,
                    start_time=form.get("start_time") or None,
                    duration_minutes=form.get("duration_minutes") or None,
                    billable=form.get("billable") == "1",
                )
                target = "/entries?msg=entry_added"
            elif path == "/entries/delete":
                service.delete_entry(int(form.get("entry_id") or 0))
                target = "/entries?msg=entry_deleted"
            elif path == "/report/mark-billed":
                service.mark_billed(
                    client_id=int(form.get("client_id") or 0),
                    month=form.get("month") or None,
                )
                target = (f"/report?client_id={form.get('client_id', '')}"
                          f"&month={quote(form.get('month', ''))}"
                          "&msg=marked_billed")
            else:
                self._error_page(404, "הדף לא נמצא.")
                return
        except (TimeDeskError, ValueError) as exc:
            back = path if path in ("/clients", "/projects", "/entries",
                                    "/report") else "/"
            self._redirect(f"{back}?err={quote(str(exc)[:300])}")
            return
        self._redirect(target)


def make_server(store: Store, host: str = "127.0.0.1", port: int = 8000,
                token: Optional[str] = None,
                allowed_hosts: Optional[object] = None,
                secure_cookies: bool = False,
                service: Optional[TimeDeskService] = None) -> _Server:
    token_bytes = _validate_token(token)
    if allowed_hosts is None:
        hosts = set(_LOOPBACK)
        normalized = _normalize_host(host)
        if normalized and normalized not in ("0.0.0.0", "::", ""):
            hosts.add(normalized)
    else:
        if isinstance(allowed_hosts, str):
            allowed_hosts = [allowed_hosts]
        hosts = {_normalize_host(h) for h in allowed_hosts}
        hosts.discard(None)
        if not hosts:
            raise ValidationError("allowed_hosts must not be empty")
    return _Server((host, port), _Handler, service or TimeDeskService(store),
                   token_bytes, hosts, secure_cookies)


def serve(store: Store, host: str = "127.0.0.1", port: int = 8000,
          token: Optional[str] = None, allowed_hosts=None,
          secure_cookies: bool = False) -> None:
    server = make_server(store, host, port, token, allowed_hosts,
                         secure_cookies)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
