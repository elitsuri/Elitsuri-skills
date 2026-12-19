"""Local Hebrew RTL web UI (standard library only).

Security model (same pattern as sibling TITAN products):
* A token of at least 16 characters (``QUOTEDESK_TOKEN``) is mandatory;
  the server refuses to start without one.
* Auth is ``Authorization: Bearer <token>`` or a session cookie issued
  by ``POST /login`` (token in the form body, never in a URL), compared
  with :func:`hmac.compare_digest`. Sessions rotate on login, are
  HttpOnly + SameSite=Strict, expire after 12h, and are capped.
* Every POST requires a CSRF token: an HMAC under a random server
  secret (never the auth token) of the session id.
* The Host header must be on an allowlist (loopback by default),
  blocking DNS-rebinding. Bodies are capped at 256 KiB, only GET/POST
  are accepted, all user data is HTML-escaped, and responses carry a
  restrictive CSP, nosniff, frame-deny and no-referrer headers.
* Request logging is disabled; the token never appears in pages/URLs.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .domain import format_ils, format_qty
from .errors import AuthError, QuoteDeskError
from .render import render_quote_html, status_he

MAX_BODY_BYTES = 256 * 1024
MIN_TOKEN_LENGTH = 16
MAX_SESSIONS = 1000
SESSION_TTL_SECONDS = 12 * 60 * 60
_COOKIE = "qd_session"

_MESSAGES = {"created": "ההצעה נוצרה.", "status": "הסטטוס עודכן.",
             "catalog": "הפריט נוסף לקטלוג.", "profile": "הפרופיל נשמר.",
             "deleted": "ההצעה נמחקה."}


def _e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _layout(title, body, csrf="", msg=""):
    nav = ""
    if csrf:
        nav = ('<nav><a href="/">לוח בקרה</a> <a href="/quotes">הצעות</a> '
               '<a href="/quotes/new">הצעה חדשה</a> '
               '<a href="/catalog">קטלוג מחירים</a> '
               '<a href="/reminders">תזכורות</a> '
               '<a href="/profile">פרופיל עסק</a> '
               f'<form method="post" action="/logout" class="inline">'
               f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
               '<button>יציאה</button></form></nav>')
    flash = f'<p class="msg">{_e(_MESSAGES.get(msg, ""))}</p>' if msg else ""
    return f"""<!DOCTYPE html><html lang="he" dir="rtl"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{_e(title)} - QuoteDesk</title><style>
body{{font-family:Arial,sans-serif;margin:20px;background:#f6f8fb;color:#111}}
main{{max-width:960px;margin:auto}} nav a{{margin-inline-end:14px}}
.card{{background:#fff;border:1px solid #dde3ea;border-radius:10px;
padding:16px;margin:14px 0}} table{{width:100%;border-collapse:collapse}}
th,td{{border-bottom:1px solid #e3e8ef;padding:8px;text-align:right}}
input,select,textarea{{padding:7px;margin:3px;max-width:100%}}
button{{padding:7px 16px;cursor:pointer}} .msg{{color:#0a6b2d;font-weight:bold}}
.err{{color:#b00020;font-weight:bold}} .inline{{display:inline}}
.stats{{display:flex;gap:12px;flex-wrap:wrap}} .stat{{background:#fff;
border:1px solid #dde3ea;border-radius:10px;padding:14px;min-width:140px}}
.stat b{{font-size:1.4em;display:block}}</style></head>
<body><main><h1>QuoteDesk - הצעות מחיר</h1>{nav}{flash}{body}
<footer><small>הצעת מחיר אינה חשבונית מס. הנתונים נשמרים מקומית בלבד.</small>
</footer></main></body></html>"""


def _csrf_field(csrf):
    return f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, store, service, token, allowed_hosts):
        self.store = store
        self.service = service
        self.token_bytes = token.encode("utf-8")
        self.secret = secrets.token_bytes(32)
        self.allowed_hosts = allowed_hosts
        self.sessions = {}  # sid -> expiry (authenticated only)
        self._lock = threading.Lock()
        super().__init__(address, _Handler)

    def csrf_for(self, sid):
        return hmac.new(self.secret, ("csrf:" + (sid or "anon")).encode(),
                        hashlib.sha256).hexdigest()

    def new_session(self):
        sid = secrets.token_urlsafe(32)
        with self._lock:
            now = time.time()
            self.sessions = {k: v for k, v in self.sessions.items()
                             if v > now}
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[sid] = now + SESSION_TTL_SECONDS
        return sid

    def session_valid(self, sid):
        if not sid:
            return False
        with self._lock:
            expiry = self.sessions.get(sid)
            if expiry is None or expiry <= time.time():
                self.sessions.pop(sid, None)
                return False
            return True

    def drop_session(self, sid):
        with self._lock:
            self.sessions.pop(sid, None)


def _normalize_host(value):
    if not value:
        return None
    host = value.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return None
        host = host[1:end]
    elif ":" in host:
        host = host.rsplit(":", 1)[0]
    return host or None


def make_server(store, service, host="127.0.0.1", port=8000, token="",
                allowed_hosts=None):
    if not token or len(token) < MIN_TOKEN_LENGTH:
        raise AuthError(
            f"QUOTEDESK_TOKEN of at least {MIN_TOKEN_LENGTH} characters "
            "is required to serve the web UI")
    hosts = {"localhost", "127.0.0.1", "::1"}
    bind = _normalize_host(host)
    if bind and bind not in ("0.0.0.0", "::"):
        hosts.add(bind)
    for extra in allowed_hosts or []:
        normalized = _normalize_host(extra)
        if normalized:
            hosts.add(normalized)
    return _Server((host, port), store, service, token, hosts)


def serve(store, service, host="127.0.0.1", port=8000, token="",
          allowed_hosts=None):
    server = make_server(store, service, host, port, token, allowed_hosts)
    print(f"QuoteDesk web UI on http://{host}:{server.server_address[1]}/ "
          "(token required)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


class _Handler(BaseHTTPRequestHandler):
    server_version = "QuoteDesk"
    sys_version = ""

    def log_message(self, *args):  # never log (tokens, client data)
        pass

    # -- plumbing --------------------------------------------------------
    def _send(self, code, body, content_type="text/html; charset=utf-8",
              extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; "
                         "img-src data:; form-action 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location, extra=None):
        self._send(303, "", extra={"Location": location, **(extra or {})})

    def _cookie_sid(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == _COOKIE:
                return value
        return ""

    def _auth(self):
        """Return (authenticated, sid_for_csrf)."""
        header = self.headers.get("Authorization") or ""
        if header.startswith("Bearer "):
            given = header[7:].encode("utf-8")
            if hmac.compare_digest(given, self.server.token_bytes):
                return True, "bearer"
            return False, ""
        sid = self._cookie_sid()
        if self.server.session_valid(sid):
            return True, sid
        return False, sid  # anon sid (login CSRF) or empty

    def _host_ok(self):
        return _normalize_host(self.headers.get("Host")) in \
            self.server.allowed_hosts

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._send(405, "method not allowed", "text/plain")

    do_PATCH = do_DELETE = do_PUT

    def _handle(self, method):
        if not self._host_ok():
            self._send(403, "forbidden host", "text/plain")
            return
        split = urlsplit(self.path)
        path, query = split.path, parse_qs(split.query)
        form = {}
        if method == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                self._send(413, "body too large", "text/plain")
                return
            raw = self.rfile.read(length).decode("utf-8", "replace")
            form = {k: v[0] for k, v in parse_qs(raw).items()}
        authed, sid = self._auth()
        if method == "POST":
            expected = self.server.csrf_for(sid if sid else "anon")
            if not hmac.compare_digest(form.get("csrf_token", ""), expected):
                self._send(403, "bad csrf token", "text/plain")
                return
        try:
            if path == "/login":
                return self._login(method, form, authed, sid)
            if not authed:
                if method == "GET":
                    return self._redirect("/login")
                return self._send(401, "unauthorized", "text/plain")
            csrf = self.server.csrf_for(sid)
            msg = query.get("msg", [""])[0]
            if method == "POST":
                return self._action(path, form, sid)
            return self._page(path, query, csrf, msg)
        except QuoteDeskError as exc:
            self._send(400, _layout("שגיאה",
                                    f'<p class="err">{_e(exc)}</p>'))
        except Exception:  # no tracebacks to the browser
            self._send(500, _layout("שגיאה", '<p class="err">שגיאה פנימית</p>'))

    def _login(self, method, form, authed, sid):
        if authed and method == "GET":
            return self._redirect("/")
        if method == "GET":
            anon = sid if sid and not self.server.session_valid(sid) \
                else secrets.token_urlsafe(24)
            csrf = self.server.csrf_for(anon)
            body = (f'<div class="card"><h2>כניסה</h2>'
                    f'<form method="post" action="/login">{_csrf_field(csrf)}'
                    '<label>טוקן גישה <input type="password" name="token" '
                    'autocomplete="current-password" required></label>'
                    '<button>כניסה</button></form></div>')
            return self._send(200, _layout("כניסה", body), extra={
                "Set-Cookie": f"{_COOKIE}={anon}; HttpOnly; "
                              "SameSite=Strict; Path=/"})
        given = form.get("token", "").encode("utf-8")
        if not hmac.compare_digest(given, self.server.token_bytes):
            time.sleep(0.3)  # blunt brute-force throttle
            return self._send(401, _layout(
                "כניסה", '<p class="err">טוקן שגוי</p>'))
        self.server.drop_session(sid)
        new_sid = self.server.new_session()
        return self._redirect("/", extra={
            "Set-Cookie": f"{_COOKIE}={new_sid}; HttpOnly; "
                          "SameSite=Strict; Path=/"})

    # -- pages -----------------------------------------------------------
    def _page(self, path, query, csrf, msg):
        svc, store = self.server.service, self.server.store
        if path == "/":
            d = svc.dashboard()
            stats = "".join(
                f'<div class="stat"><b>{_e(v)}</b>{_e(k)}</div>' for k, v in [
                    ("הצעות", d["total_quotes"]),
                    ("נשלחו וממתינות", d["by_status"]["sent"]),
                    ("אושרו", d["by_status"]["approved"]),
                    ("סך מאושר", format_ils(d["approved_total"])),
                    ("ממתין לאישור", format_ils(d["pending_total"])),
                    ("תזכורות (7+ ימים)", d["reminders_due"]),
                ])
            body = f'<div class="stats">{stats}</div>' + \
                self._quotes_table(store.list_quotes(limit=10))
        elif path == "/quotes":
            status = query.get("status", [""])[0]
            search = query.get("search", [""])[0]
            body = ('<div class="card"><form method="get" action="/quotes">'
                    '<input name="search" placeholder="חיפוש לקוח/מספר" '
                    f'value="{_e(search)}"><select name="status">'
                    '<option value="">כל הסטטוסים</option>' + "".join(
                        f'<option value="{s}"'
                        f'{" selected" if s == status else ""}>'
                        f'{status_he(s)}</option>'
                        for s in ("draft", "sent", "approved", "rejected"))
                    + '</select><button>סינון</button></form></div>'
                    + self._quotes_table(
                        store.list_quotes(status=status, search=search)))
        elif path == "/quotes/new":
            body = self._new_quote_form(csrf)
        elif path == "/quote":
            quote = store.get_quote(query.get("id", [""])[0])
            body = self._quote_detail(quote, csrf)
        elif path == "/print":
            quote = store.get_quote(query.get("id", [""])[0])
            return self._send(200, render_quote_html(svc.profile(), quote))
        elif path == "/catalog":
            rows = "".join(
                f"<tr><td>{i['id']}</td><td>{_e(i['category'])}</td>"
                f"<td>{_e(i['name'])}</td><td>{_e(format_ils(i['unit_price']))}"
                f"</td><td>{_e(i['unit'])}</td></tr>"
                for i in store.list_catalog())
            body = (f'<div class="card"><h2>קטלוג מחירים</h2><table>'
                    '<tr><th>#</th><th>קטגוריה</th><th>פריט</th>'
                    f'<th>מחיר</th><th>יחידה</th></tr>{rows}</table></div>'
                    '<div class="card"><h3>פריט חדש</h3>'
                    '<form method="post" action="/catalog">'
                    f'{_csrf_field(csrf)}'
                    '<input name="name" placeholder="שם הפריט" required>'
                    '<input name="unit_price" placeholder="מחיר לפני מע&quot;מ" required>'
                    '<input name="category" placeholder="קטגוריה">'
                    '<input name="unit" placeholder="יחידה">'
                    '<button>הוספה</button></form></div>')
        elif path == "/reminders":
            try:
                days = max(0, int(query.get("days", ["7"])[0]))
            except ValueError:
                days = 7
            due = svc.reminders(days)
            rows = "".join(
                f"<tr><td><a href=\"/quote?id={q['id']}\">{_e(q['number'])}"
                f"</a></td><td>{_e(q['client_name'])}</td>"
                f"<td>{_e(q['client_phone'])}</td>"
                f"<td>{q['days_waiting']} ימים</td>"
                f"<td>{_e(format_ils(q['grand_total']))}</td>"
                f"<td>{'פג תוקף' if q['expired'] else ''}</td></tr>"
                for q in due)
            body = (f'<div class="card"><h2>תזכורות: נשלחו לפני {days}+ ימים '
                    'ולא אושרו</h2><table><tr><th>מספר</th><th>לקוח</th>'
                    '<th>טלפון</th><th>ממתינה</th><th>סכום</th><th></th></tr>'
                    f'{rows}</table></div>')
        elif path == "/profile":
            p = svc.profile()
            fields = [("business_name", "שם העסק"), ("dealer_number", "עוסק/ח.פ"),
                      ("phone", "טלפון"), ("email", "אימייל"),
                      ("address", "כתובת"), ("logo_path", "נתיב ללוגו (אופציונלי)"),
                      ("number_prefix", "קידומת מספר"),
                      ("default_payment_terms", "תנאי תשלום ברירת מחדל"),
                      ("default_validity_days", "תוקף בימים"),
                      ("default_vat_rate", "מע\"מ %")]
            inputs = "".join(
                f'<label>{label} <input name="{name}" '
                f'value="{_e(p[name])}"></label><br>'
                for name, label in fields)
            body = ('<div class="card"><h2>פרופיל עסק</h2>'
                    '<form method="post" action="/profile">'
                    f'{_csrf_field(csrf)}{inputs}'
                    '<button>שמירה</button></form></div>')
        else:
            return self._send(404, _layout("לא נמצא", "<p>הדף לא נמצא</p>", csrf))
        self._send(200, _layout("QuoteDesk", body, csrf, msg))

    def _quotes_table(self, quotes):
        rows = "".join(
            f"<tr><td><a href=\"/quote?id={q['id']}\">{_e(q['number'])}</a></td>"
            f"<td>{_e(q['client_name'])}</td><td>{_e(status_he(q['status']))}</td>"
            f"<td>{q['issue_date'].isoformat()}</td>"
            f"<td>{_e(format_ils(q['grand_total']))}</td></tr>"
            for q in quotes)
        return ('<div class="card"><table><tr><th>מספר</th><th>לקוח</th>'
                f'<th>סטטוס</th><th>תאריך</th><th>סה"כ</th></tr>{rows}'
                '</table></div>')

    def _new_quote_form(self, csrf):
        catalog = self.server.store.list_catalog()
        options = '<option value="">— פריט חופשי —</option>' + "".join(
            f'<option value="{i["id"]}">{_e(i["name"])} '
            f'({_e(format_ils(i["unit_price"]))})</option>' for i in catalog)
        item_rows = ""
        for n in range(6):
            item_rows += (
                f'<div><select name="catalog_{n}">{options}</select>'
                f'<input name="desc_{n}" placeholder="תיאור חופשי">'
                f'<input name="qty_{n}" placeholder="כמות" size="6">'
                f'<input name="price_{n}" placeholder="מחיר" size="9">'
                f'<input name="unit_{n}" placeholder="יחידה" size="8"></div>')
        return ('<div class="card"><h2>הצעת מחיר חדשה</h2>'
                '<p>המחירים לפני מע"מ (18%) אלא אם סומן אחרת. '
                'הצעת מחיר אינה חשבונית מס.</p>'
                '<form method="post" action="/quotes/new">'
                f'{_csrf_field(csrf)}'
                '<input name="client_name" placeholder="שם לקוח" required>'
                '<input name="client_phone" placeholder="טלפון">'
                '<input name="client_email" placeholder="אימייל">'
                '<input name="client_address" placeholder="כתובת"><br>'
                + item_rows +
                '<label>הנחה % <input name="discount_percent" size="5"></label>'
                '<label>או הנחה ₪ <input name="discount_amount" size="7"></label>'
                '<label>תוקף בימים <input name="validity_days" size="5"></label>'
                '<label><input type="checkbox" name="vat_included"> '
                'המחירים כוללים מע"מ</label>'
                '<label><input type="checkbox" name="sent"> סמן כנשלחה</label><br>'
                '<textarea name="payment_terms" placeholder="תנאי תשלום" '
                'rows="2" cols="60"></textarea><br>'
                '<textarea name="notes" placeholder="הערות" rows="2" '
                'cols="60"></textarea><br><button>יצירת הצעה</button>'
                '</form></div>')

    def _quote_detail(self, quote, csrf):
        buttons = "".join(
            f'<form method="post" action="/quote/status" class="inline">'
            f'{_csrf_field(csrf)}<input type="hidden" name="id" '
            f'value="{quote["id"]}"><input type="hidden" name="status" '
            f'value="{s}"><button>{label}</button></form> '
            for s, label in (("sent", "סמן כנשלחה"), ("approved", "אושרה"),
                             ("rejected", "נדחתה"), ("draft", "חזרה לטיוטה")))
        return (f'<div class="card"><p><a href="/print?id={quote["id"]}">'
                'תצוגת הדפסה / PDF</a></p>' + buttons + '</div>'
                + render_quote_html(self.server.service.profile(), quote,
                                    standalone=False))

    # -- actions ---------------------------------------------------------
    def _action(self, path, form, sid):
        svc = self.server.service
        if path == "/logout":
            self.server.drop_session(sid)
            return self._redirect("/login", extra={
                "Set-Cookie": f"{_COOKIE}=; HttpOnly; SameSite=Strict; "
                              "Path=/; Max-Age=0"})
        if path == "/catalog":
            svc.add_catalog_item(form.get("name", ""), form.get("unit_price", ""),
                                 category=form.get("category", ""),
                                 unit=form.get("unit", ""))
            return self._redirect("/catalog?msg=catalog")
        if path == "/profile":
            svc.set_profile(
                business_name=form.get("business_name", ""),
                dealer_number=form.get("dealer_number", ""),
                phone=form.get("phone", ""), email=form.get("email", ""),
                address=form.get("address", ""),
                logo_path=form.get("logo_path", ""),
                number_prefix=form.get("number_prefix", "QD"),
                default_payment_terms=form.get("default_payment_terms", ""),
                default_validity_days=form.get("default_validity_days", "30"),
                default_vat_rate=form.get("default_vat_rate", "18"))
            return self._redirect("/profile?msg=profile")
        if path == "/quote/status":
            quote = svc.set_status(form.get("id", ""), form.get("status", ""))
            return self._redirect(f"/quote?id={quote['id']}&msg=status")
        if path == "/quotes/new":
            items = []
            for n in range(6):
                catalog_id = form.get(f"catalog_{n}", "")
                desc = form.get(f"desc_{n}", "").strip()
                qty = form.get(f"qty_{n}", "").strip() or "1"
                if catalog_id:
                    spec = {"catalog_id": int(catalog_id), "quantity": qty}
                    if desc:
                        spec["description"] = desc
                    if form.get(f"price_{n}", "").strip():
                        spec["unit_price"] = form[f"price_{n}"]
                    items.append(spec)
                elif desc:
                    items.append({"description": desc, "quantity": qty,
                                  "unit_price": form.get(f"price_{n}", ""),
                                  "unit": form.get(f"unit_{n}", "")})
            if not items:
                raise QuoteDeskError("יש להוסיף לפחות פריט אחד")
            quote = svc.create_quote(
                client_name=form.get("client_name", ""), items=items,
                client_phone=form.get("client_phone", ""),
                client_email=form.get("client_email", ""),
                client_address=form.get("client_address", ""),
                discount_percent=form.get("discount_percent") or 0,
                discount_amount=form.get("discount_amount") or 0,
                validity_days=(form["validity_days"]
                               if form.get("validity_days") else None),
                payment_terms=(form["payment_terms"]
                               if form.get("payment_terms") else None),
                notes=form.get("notes", ""),
                vat_included=bool(form.get("vat_included")),
                status="sent" if form.get("sent") else "draft")
            return self._redirect(f"/quote?id={quote['id']}&msg=created")
        return self._send(404, "not found", "text/plain")
