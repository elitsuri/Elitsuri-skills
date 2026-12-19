"""Token-protected local web UI, Hebrew RTL, server-rendered.

Security: binds 127.0.0.1 by default, requires a token (header
X-LawDesk-Token, ?token=, or form field), validates Host, escapes all
output, caps request body size, never reflects the token into pages
except in same-origin form fields needed for POST.
"""
from __future__ import annotations

import html
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import domain as d
from .errors import LawDeskError

MAX_BODY = 64 * 1024
AREA_HE = {"civil": "אזרחי", "family": "משפחה", "criminal": "פלילי",
           "real_estate": "מקרקעין", "labor": "עבודה",
           "commercial": "מסחרי", "tax": "מסים",
           "administrative": "מנהלי", "inheritance": "ירושה",
           "other": "אחר"}
STATUS_HE = {"open": "פתוח", "active": "פעיל", "on_hold": "מוקפא",
             "closed": "סגור", "archived": "בארכיון"}
KIND_HE = {"hearing": "דיון", "filing": "הגשה", "response": "תגובה",
           "payment": "תשלום", "meeting": "פגישה", "other": "אחר"}


def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def page(title, body):
    return f"""<!doctype html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} — LawDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;
margin:0;padding:20px}}h1{{font-size:22px}}h2{{font-size:17px;margin-top:26px}}
table{{border-collapse:collapse;width:100%;background:#1e293b}}
td,th{{padding:8px 10px;border-bottom:1px solid #334155;text-align:right}}
.card{{background:#1e293b;border-radius:10px;padding:14px;margin:8px 0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}}
.big{{font-size:24px;font-weight:700}}input,select,button{{padding:8px;
border-radius:6px;border:1px solid #475569;background:#0f172a;color:#e2e8f0}}
button{{background:#2563eb;border:0;cursor:pointer}}a{{color:#93c5fd}}
.warn{{color:#fbbf24}}.bad{{color:#f87171}}
</style></head><body>{body}</body></html>"""


def render_dashboard(service, token):
    dash = service.dashboard()
    deadlines = service.upcoming_deadlines(14)
    overdue = service.overdue_deadlines()
    matters = service.list_matters()
    t = esc(token)
    cards = "".join(
        f'<div class="card"><div>{esc(label)}</div>'
        f'<div class="big">{esc(value)}</div></div>'
        for label, value in [
            ("לקוחות", dash["clients"]),
            ("תיקים פתוחים", dash["open_matters"]),
            ("מועדים באיחור", dash["overdue_deadlines"]),
            ("מועדים ב־7 ימים", dash["deadlines_next_7_days"]),
            ("חוב פתוח", d.format_shekels(dash["arrears_cents"])),
            ("שעות לא מחויבות", f"{dash['unbilled_minutes'] / 60:.1f}"),
            ("יתרת נאמנות", d.format_shekels(dash["trust_total_cents"])),
        ])
    def deadline_rows(rows):
        if not rows:
            return '<tr><td colspan="5">אין מועדים</td></tr>'
        return "".join(
            f"<tr><td>{esc(r['due_at'].replace('T', ' '))}</td>"
            f"<td>{esc(KIND_HE.get(r['kind'], r['kind']))}</td>"
            f"<td>{esc(r['title'])}</td><td>{esc(r['matter_title'])}</td>"
            f"<td>{esc(r['client_name'])}</td></tr>" for r in rows)
    matter_rows = "".join(
        f"<tr><td>{r['id']}</td><td>{esc(r['title'])}</td>"
        f"<td>{esc(r['client_name'])}</td>"
        f"<td>{esc(AREA_HE.get(r['area'], r['area']))}</td>"
        f"<td>{esc(STATUS_HE.get(r['status'], r['status']))}</td>"
        f"<td>{esc(r['case_number'])}</td></tr>" for r in matters) \
        or '<tr><td colspan="6">אין תיקים עדיין</td></tr>'
    client_rows = "".join(
        f"<tr><td>{r['id']}</td><td>{esc(r['name'])}</td>"
        f"<td>{esc(r['phone'])}</td><td>{esc(r['email'])}</td></tr>"
        for r in service.list_clients()) \
        or '<tr><td colspan="4">אין לקוחות עדיין</td></tr>'
    body = f"""
<h1>LawDesk Pro — ניהול משרד עורכי דין</h1>
<div class="grid">{cards}</div>
<h2 class="bad">מועדים באיחור</h2>
<table><tr><th>מתי</th><th>סוג</th><th>כותרת</th><th>תיק</th><th>לקוח</th></tr>
{deadline_rows(overdue)}</table>
<h2>מועדים קרובים (14 יום)</h2>
<table><tr><th>מתי</th><th>סוג</th><th>כותרת</th><th>תיק</th><th>לקוח</th></tr>
{deadline_rows(deadlines)}</table>
<h2>תיקים</h2>
<table><tr><th>#</th><th>כותרת</th><th>לקוח</th><th>תחום</th><th>סטטוס</th>
<th>מספר תיק</th></tr>{matter_rows}</table>
<h2>לקוחות</h2>
<table><tr><th>#</th><th>שם</th><th>טלפון</th><th>אימייל</th></tr>
{client_rows}</table>
<h2>לקוח חדש</h2>
<form method="post" action="/clients">
<input type="hidden" name="token" value="{t}">
<input name="name" placeholder="שם לקוח" required>
<input name="phone" placeholder="טלפון">
<input name="email" placeholder="אימייל">
<button type="submit">הוסף לקוח</button></form>
<p>הערכה בלבד — המערכת אינה תחליף ליומן בית המשפט. בדקו מועדים מול
נט־המשפט.</p>"""
    return page("לוח בקרה", body)


def make_handler(service, token, allow_any_host=False):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LawDeskPro/1.0"

        def log_message(self, *args):
            pass

        def _authorized(self, parsed, form=None):
            supplied = self.headers.get("X-LawDesk-Token") \
                or parse_qs(parsed.query).get("token", [""])[0] \
                or (form or {}).get("token", [""])[0]
            return secrets.compare_digest(str(supplied).encode("utf-8"),
                                          token.encode("utf-8"))

        def _host_ok(self):
            if allow_any_host:
                return True
            host = (self.headers.get("Host") or "").strip().lower()
            if host.startswith("["):
                host = host[1:].split("]")[0]
            else:
                host = host.split(":")[0]
            return host in ("127.0.0.1", "localhost", "::1")

        def _send(self, code, body, content_type="text/html; charset=utf-8"):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; "
                             "form-action 'self'; base-uri 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parsed = urlparse(self.path)
            if not self._host_ok():
                return self._send(403, "forbidden host")
            if not self._authorized(parsed):
                return self._send(401, page("נדרש טוקן",
                                            "<h1>נדרש טוקן גישה</h1>"))
            try:
                if parsed.path == "/":
                    return self._send(200, render_dashboard(service, token))
                if parsed.path == "/api/dashboard":
                    return self._send(
                        200, json.dumps(service.dashboard(),
                                        ensure_ascii=False),
                        "application/json; charset=utf-8")
                if parsed.path == "/api/deadlines":
                    return self._send(
                        200, json.dumps(service.upcoming_deadlines(30),
                                        ensure_ascii=False),
                        "application/json; charset=utf-8")
                return self._send(404, "not found")
            except LawDeskError as exc:
                return self._send(400, esc(str(exc)))

        def do_POST(self):
            parsed = urlparse(self.path)
            if not self._host_ok():
                return self._send(403, "forbidden host")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(400, "bad content-length")
            if length < 0 or length > MAX_BODY:
                return self._send(413, "body too large")
            raw = self.rfile.read(length).decode("utf-8", "replace")
            form = parse_qs(raw)
            if not self._authorized(parsed, form):
                return self._send(401, "unauthorized")
            try:
                if parsed.path == "/clients":
                    service.add_client(
                        form.get("name", [""])[0],
                        phone=form.get("phone", [""])[0],
                        email=form.get("email", [""])[0])
                    self.send_response(303)
                    self.send_header("Location", f"/?token={token}")
                    self.end_headers()
                    return
                return self._send(404, "not found")
            except LawDeskError as exc:
                return self._send(400, page("שגיאה",
                                            f"<h1>{esc(str(exc))}</h1>"))

    return Handler


def serve(service, host="127.0.0.1", port=8770, token=None):
    token = token or secrets.token_urlsafe(24)
    allow_any = host not in ("127.0.0.1", "localhost", "::1")
    server = ThreadingHTTPServer(
        (host, port), make_handler(service, token, allow_any_host=allow_any))
    if allow_any:
        print("WARNING: binding beyond localhost over plain HTTP; "
              "use a TLS reverse proxy and keep the token secret.")
    print(f"LawDesk Pro: http://{host}:{port}/?token={token}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return token
