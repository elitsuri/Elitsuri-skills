"""SystemDesk Ops — ממשק Web מקומי (stdlib בלבד).

אבטחה:
- אם הוגדר token, כל נתיב חוץ מ־GET /api/health דורש אותו
  (כותרת ``X-Token`` או ``Authorization: Bearer <token>``), בהשוואה קבועת־זמן
  על bytes, כך שגם token לא־ASCII לא גורם לשגיאת שרת.
- מניעת CSRF / DNS-rebinding: כותרת ``Host`` חייבת להיות localhost /
  127.0.0.1 / ::1 (עם פורט אופציונלי), אלא אם סופק token תקין; כותרת
  ``Origin``, אם קיימת, חייבת להתאים ל־``Host``; בקשות POST/PATCH חייבות
  ``Content-Type: application/json`` (טופס מדפדפן זר לא יכול לשלוח זאת).
- גוף בקשה מוגבל ל־1MB; מעבר לכך מוחזרת שגיאת 413.
- כל ערך שמוצג ב־HTML עובר ``html.escape`` (מניעת XSS).
- שגיאות מוחזרות כ־JSON ``{"error": "..."}`` בלבד, בלי stack trace ללקוח,
  גם לשיטות לא נתמכות ולשגיאות מסד נתונים.
- כותרות אבטחה בכל תגובה; שרת נקשר כברירת מחדל ל־127.0.0.1 בלבד.
"""

from __future__ import annotations

import html
import hmac
import json
import math
import re
import socket
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from .domain import TABLES
from .errors import NotFoundError, ValidationError
from .store import Store

MAX_BODY_BYTES = 1_048_576  # 1MB
MAX_LIMIT = 10_000
READ_ONLY_TABLES = frozenset({"audit_log"})
ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PATCH", "DELETE"})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_INT64_MAX = 9_223_372_036_854_775_807
_DIGITS_RE = re.compile(r"[0-9]+\Z")
# אחרי דחיית בקשה עם גוף שלא נקרא מנקזים עד גבול זה כדי שהלקוח יספיק
# לקרוא את התגובה בלי RST; מעבר לכך פשוט סוגרים את החיבור.
_MAX_DRAIN_BYTES = 8 * 1_048_576

_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"),
    ("Cache-Control", "no-store"),
)


def _coerce_filter_value(value: str):
    """המרת ערך query-string למספר כשאפשר, אחרת מחרוזת כמות שהיא.

    מספרים ענקיים לא מומרים (יישארו מחרוזת וייכשלו בולידציה כ־400),
    כדי שלא יגיעו ל־SQLite ויגרמו ל־OverflowError.
    """
    if re.fullmatch(r"-?[0-9]{1,19}", value):
        try:
            number = int(value)
        except ValueError:
            number = None
        if number is not None and abs(number) <= _INT64_MAX:
            return number
        return value
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return value
    return number if math.isfinite(number) else value


def _parse_authority(value: str | None):
    """פירוק כותרת Host ל־(hostname, port|None), או None אם לא תקינה."""
    if not value or value != value.strip():
        return None
    if any(ch in value for ch in " \t\r\n/@?#\\"):
        return None
    value = value.lower()
    port_text = None
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return None
        host, rest = value[1:end], value[end + 1:]
        if rest:
            if not rest.startswith(":"):
                return None
            port_text = rest[1:]
    elif value.count(":") == 1:
        host, port_text = value.split(":")
    else:
        # בלי נקודתיים — hostname רגיל; עם כמה — IPv6 בלי סוגריים (למשל ::1).
        host = value
    if not host:
        return None
    if port_text is None:
        return host, None
    if not _DIGITS_RE.fullmatch(port_text):
        return None
    try:
        port = int(port_text)
    except ValueError:
        return None
    if port > 65_535:
        return None
    return host, port


def _is_local_host(value: str | None) -> bool:
    parsed = _parse_authority(value)
    return parsed is not None and parsed[0] in LOCAL_HOSTS


def _origin_matches_host(origin: str, host_header: str | None) -> bool:
    """Origin (אם קיים) חייב להיות אותו host כמו כותרת Host.

    הפורט מושווה כששני הצדדים ציינו אותו במפורש; hostname חייב להתאים תמיד.
    """
    parsed_host = _parse_authority(host_header)
    if parsed_host is None:
        return False
    if not origin or origin != origin.strip() or any(
            ch in origin for ch in " \t\r\n\\"):
        return False
    try:
        parts = urlsplit(origin)
        hostname = parts.hostname
        port = parts.port  # עלול לזרוק ValueError על פורט לא תקין
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not hostname:
        return False
    if parts.username or parts.password or parts.query or parts.fragment:
        return False
    if parts.path not in ("", "/"):
        return False
    if hostname.lower() != parsed_host[0]:
        return False
    if port is not None and parsed_host[1] is not None and port != parsed_host[1]:
        return False
    return True


class _Handler(BaseHTTPRequestHandler):
    server_version = "SystemDeskOps/1.0"
    protocol_version = "HTTP/1.1"

    # -- תשתית ---------------------------------------------------------
    @property
    def _app(self) -> "_Server":
        return self.server  # type: ignore[return-value]

    def log_message(self, format, *args):  # noqa: A002 - חתימת stdlib
        # לא מדפיסים לוג גישה (עלול להכיל נתיבים/פרמטרים); שגיאות פנימיות ל־stderr.
        pass

    def _open_store(self):
        """Store חדש לכל בקשה (בטוח ל־threads); ל־:memory: חנות משותפת עם נעילה."""
        if self._app.shared_store is not None:
            return self._app.shared_store, False
        return Store(self._app.db_path), True

    def _unread_body_length(self) -> int | None:
        """אורך גוף שלא נקרא, 0 אם אין, או None אם לא ניתן לדעת בבטחה."""
        if getattr(self, "_body_consumed", False):
            return 0
        if self.headers.get("Transfer-Encoding") is not None:
            return None
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        raw = raw.strip()
        if not _DIGITS_RE.fullmatch(raw):
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def _send(self, status: int, body: bytes, content_type: str,
              extra_headers=()) -> None:
        unread = self._unread_body_length()
        if unread is None or unread > 0:
            # גוף שלא נקרא היה מתפרש כבקשה הבאה על חיבור keep-alive.
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in _SECURITY_HEADERS:
            self.send_header(name, value)
        for name, value in extra_headers:
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self._response_sent = True
        if self.command != "HEAD":
            self.wfile.write(body)
        if unread:
            self._drain_unread_body(unread)

    def _drain_unread_body(self, length: int) -> None:
        """ניקוז גוף דחוי (עד גבול) אחרי שליחת התגובה, למניעת RST ללקוח."""
        if length > _MAX_DRAIN_BYTES:
            return
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(2)
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(65_536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        except (OSError, ValueError):
            pass

    def _send_json(self, status: int, payload, extra_headers=()) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra_headers)

    def _send_error_json(self, status: int, message: str, extra_headers=()) -> None:
        self._send_json(status, {"error": message}, extra_headers)

    def _method_not_allowed(self) -> None:
        self._send_error_json(
            405, "השיטה אינה נתמכת",
            extra_headers=(("Allow", ", ".join(sorted(ALLOWED_METHODS))),))

    def send_error(self, code, message=None, explain=None):
        """גם שגיאות פרוטוקול של stdlib חוזרות כ־JSON עם כותרות אבטחה, לא HTML."""
        self.close_connection = True
        text = {
            400: "בקשה לא תקינה",
            403: "הגישה נדחתה",
            404: "הנתיב לא נמצא",
            405: "השיטה אינה נתמכת",
            413: "גוף הבקשה גדול מהמותר",
            414: "הכתובת ארוכה מדי",
            431: "כותרות הבקשה גדולות מדי",
            501: "השיטה אינה נתמכת",
        }.get(code, "שגיאה בשרת")
        try:
            self._send_error_json(code, text)
        except Exception:
            pass

    def _supplied_token(self) -> str | None:
        supplied = self.headers.get("X-Token")
        if supplied is None:
            auth = self.headers.get("Authorization", "")
            if auth[:7].lower() == "bearer ":
                supplied = auth[7:].strip(" \t")
        return supplied

    def _token_valid(self) -> bool:
        """האם סופק token תקין (כשלא הוגדר token — False, אין מה לאמת)."""
        token = self._app.token
        if not token:
            return False
        supplied = self._supplied_token()
        if not supplied:
            return False
        # כותרות HTTP מפוענחות כ־latin-1; קידוד חזרה משחזר את ה־bytes
        # המקוריים, וההשוואה מול token ב־UTF-8 לא נופלת על לא־ASCII.
        try:
            supplied_bytes = supplied.encode("latin-1")
        except UnicodeEncodeError:
            supplied_bytes = supplied.encode("utf-8")
        token_bytes = token if isinstance(token, bytes) else str(token).encode("utf-8")
        return hmac.compare_digest(supplied_bytes, token_bytes)

    def _authorized(self) -> bool:
        return not self._app.token or self._token_valid()

    def _guard_host_and_origin(self) -> bool:
        """בדיקת DNS-rebinding/CSRF; מחזיר False אם כבר נשלחה שגיאה."""
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        if len(hosts) > 1 or len(origins) > 1:
            self._send_error_json(403, "כותרות הבקשה אינן תקינות")
            return False
        host = hosts[0] if hosts else None
        if not self._token_valid() and not _is_local_host(host):
            self._send_error_json(403, "Host לא מורשה")
            return False
        if origins and not _origin_matches_host(origins[0], host):
            self._send_error_json(403, "Origin אינו תואם ל־Host")
            return False
        return True

    def _has_json_content_type(self) -> bool:
        content_type = self.headers.get("Content-Type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        return media_type == "application/json"

    def _read_json_body(self):
        """מחזיר dict, או None אם כבר נשלחה שגיאה."""
        if not self._has_json_content_type():
            self._send_error_json(415, "Content-Type חייב להיות application/json")
            return None
        if self.headers.get("Transfer-Encoding") is not None:
            self._send_error_json(400, "Transfer-Encoding אינו נתמך")
            return None
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) > 1:
            self._send_error_json(400, "אורך גוף לא תקין")
            return None
        raw_length = lengths[0].strip() if lengths else None
        if raw_length is None:
            self._send_error_json(400, "חסר גוף בקשה")
            return None
        if not _DIGITS_RE.fullmatch(raw_length):
            self._send_error_json(400, "אורך גוף לא תקין")
            return None
        try:
            length = int(raw_length)
        except ValueError:
            self._send_error_json(400, "אורך גוף לא תקין")
            return None
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            self._send_error_json(413, "גוף הבקשה גדול מהמותר (1MB)")
            return None
        raw = self.rfile.read(length) if length else b""
        self._body_consumed = True
        if not raw:
            self._send_error_json(400, "גוף בקשה ריק")
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError, OverflowError):
            self._send_error_json(400, "גוף הבקשה אינו JSON תקין")
            return None
        if not isinstance(data, dict):
            self._send_error_json(400, "גוף הבקשה חייב להיות אובייקט JSON")
            return None
        return data

    # -- ניתוב ----------------------------------------------------------
    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_PATCH(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()

    def do_OPTIONS(self):
        self._dispatch()

    def do_TRACE(self):
        self._dispatch()

    def do_CONNECT(self):
        self._dispatch()

    def __getattr__(self, name):
        # כל שיטה אחרת (FOO, BREW, ...) מגיעה לניתוב ומקבלת 405 JSON,
        # במקום 501 HTML של BaseHTTPRequestHandler.
        if name.startswith("do_") and len(name) > 3:
            return self._dispatch
        raise AttributeError(name)

    def _dispatch(self) -> None:
        self._body_consumed = False
        self._response_sent = False
        try:
            self._route()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OverflowError:
            self._send_clean_error(400, "ערך מספרי גדול מדי")
        except sqlite3.Error:
            print("systemdesk web: שגיאת מסד נתונים", file=sys.stderr)
            self._send_clean_error(500, "שגיאת מסד נתונים")
        except Exception:  # לא חושפים פרטים ללקוח
            print("systemdesk web: שגיאה פנימית בטיפול בבקשה", file=sys.stderr)
            self._send_clean_error(500, "שגיאה פנימית בשרת")

    def _send_clean_error(self, status: int, message: str) -> None:
        if getattr(self, "_response_sent", False):
            self.close_connection = True
            return
        try:
            self._send_error_json(status, message)
        except Exception:
            pass

    def _route(self) -> None:
        parts = urlsplit(self.path)
        path = unquote(parts.path)
        if len(path) > 1:
            path = path.rstrip("/") or "/"
        query = {k: v[0] for k, v in
                 parse_qs(parts.query, keep_blank_values=True).items()}
        method = self.command

        # קודם Host/Origin (DNS-rebinding/CSRF), אחר כך token, אחר כך ניתוב.
        if not self._guard_host_and_origin():
            return

        if method not in ALLOWED_METHODS:
            # שיטה לא נתמכת: בדיקת token לפני 405, ותמיד JSON עם כותרות אבטחה.
            if not self._authorized():
                return self._send_error_json(401, "נדרש token תקין")
            return self._method_not_allowed()

        if method in ("POST", "PATCH") and not self._has_json_content_type():
            if not self._authorized():
                return self._send_error_json(401, "נדרש token תקין")
            return self._send_error_json(
                415, "Content-Type חייב להיות application/json")

        if path == "/api/health":
            if method not in ("GET", "HEAD"):
                return self._method_not_allowed()
            return self._send_json(200, {"status": "ok", "service": "systemdesk-ops"})

        if not self._authorized():
            return self._send_error_json(401, "נדרש token תקין")

        if path == "/":
            if method not in ("GET", "HEAD"):
                return self._method_not_allowed()
            return self._dashboard_html()

        segments = [seg for seg in path.split("/") if seg]
        if not segments or segments[0] != "api" or len(segments) > 3:
            return self._send_error_json(404, "הנתיב לא נמצא")

        if len(segments) == 2 and segments[1] in ("dashboard", "report"):
            if method != "GET":
                return self._method_not_allowed()
            return self._api_dashboard() if segments[1] == "dashboard" else self._api_report()

        table = segments[1] if len(segments) >= 2 else ""
        if table not in TABLES:
            return self._send_error_json(404, "הטבלה לא נמצאה")

        record_id = None
        if len(segments) == 3:
            if not _DIGITS_RE.fullmatch(segments[2]):
                return self._send_error_json(404, "הרשומה לא נמצאה")
            try:
                record_id = int(segments[2])
            except ValueError:
                return self._send_error_json(400, "מזהה הרשומה גדול מדי")
            if record_id > _INT64_MAX:
                return self._send_error_json(400, "מזהה הרשומה גדול מדי")

        if method == "GET" and record_id is None:
            return self._api_list(table, query)
        if method == "GET":
            return self._api_get(table, record_id)
        if method in ("POST", "PATCH", "DELETE"):
            if table in READ_ONLY_TABLES:
                return self._send_error_json(403, "טבלה זו לקריאה בלבד")
            if method == "POST" and record_id is None:
                return self._api_create(table)
            if method == "PATCH" and record_id is not None:
                return self._api_update(table, record_id)
            if method == "DELETE" and record_id is not None:
                return self._api_delete(table, record_id)
            return self._method_not_allowed()
        return self._method_not_allowed()

    # -- פעולות API -----------------------------------------------------
    def _with_store(self, fn):
        store, owned = None, False
        try:
            store, owned = self._open_store()
            lock = self._app.store_lock if not owned else threading.Lock()
            with lock:
                return fn(store)
        except ValidationError as exc:
            return self._send_clean_error(400, str(exc)[:500] or "שגיאת ולידציה")
        except NotFoundError:
            return self._send_clean_error(404, "הרשומה לא נמצאה")
        except OverflowError:
            return self._send_clean_error(400, "ערך מספרי גדול מדי")
        except (sqlite3.IntegrityError, sqlite3.DataError):
            return self._send_clean_error(400, "הנתונים אינם תקינים למסד הנתונים")
        except sqlite3.Error:
            print("systemdesk web: שגיאת מסד נתונים", file=sys.stderr)
            return self._send_clean_error(500, "שגיאת מסד נתונים")
        finally:
            if owned and store is not None:
                try:
                    store.close()
                except Exception:
                    pass

    def _api_list(self, table: str, query: dict) -> None:
        limit = None
        filters = {}
        for key, value in query.items():
            if key == "limit":
                if not re.fullmatch(r"-?[0-9]+", value):
                    return self._send_error_json(400, "פרמטר limit חייב להיות מספר שלם")
                try:
                    limit = int(value)
                except ValueError:
                    return self._send_error_json(400, "פרמטר limit חייב להיות מספר שלם")
                if limit < 0:
                    return self._send_error_json(400, "פרמטר limit לא יכול להיות שלילי")
                if limit > MAX_LIMIT:
                    return self._send_error_json(
                        400, f"פרמטר limit גדול מהמותר (מקסימום {MAX_LIMIT})")
            else:
                filters[key] = _coerce_filter_value(value)
        self._with_store(
            lambda store: self._send_json(200, store.list(table, filters=filters or None, limit=limit))
        )

    def _api_get(self, table: str, record_id: int) -> None:
        self._with_store(lambda store: self._send_json(200, store.get(table, record_id)))

    def _api_create(self, table: str) -> None:
        data = self._read_json_body()
        if data is None:
            return
        self._with_store(lambda store: self._send_json(201, store.add(table, data)))

    def _api_update(self, table: str, record_id: int) -> None:
        data = self._read_json_body()
        if data is None:
            return
        self._with_store(lambda store: self._send_json(200, store.update(table, record_id, data)))

    def _api_delete(self, table: str, record_id: int) -> None:
        def _delete(store):
            if not store.delete(table, record_id):
                return self._send_error_json(404, "הרשומה לא נמצאה")
            return self._send_json(200, {"ok": True, "deleted": True, "id": record_id})

        self._with_store(_delete)

    def _api_dashboard(self) -> None:
        from . import reports  # ייבוא מקומי: CRUD/health לא תלויים בדוחות

        self._with_store(
            lambda store: self._send_json(200, reports.dashboard_dict(store.all_data()))
        )

    def _api_report(self) -> None:
        from . import reports

        self._with_store(
            lambda store: self._send_json(200, {"report": reports.kpi_report(store.all_data())})
        )

    # -- דשבורד HTML ----------------------------------------------------
    def _dashboard_html(self) -> None:
        from . import reports

        def _render(store):
            data = store.all_data()
            dashboard = reports.dashboard_dict(data)
            body = _render_dashboard_html(dashboard, data).encode("utf-8")
            self._send(200, body, "text/html; charset=utf-8")

        self._with_store(_render)


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _flatten_scalars(value, prefix: str = ""):
    """זוגות (מפתח, ערך) סקלריים מתוך dict מקונן, לתצוגת KPI."""
    if isinstance(value, dict):
        for key in sorted(value, key=str):
            yield from _flatten_scalars(value[key], f"{prefix}{key}.")
    elif isinstance(value, (list, tuple)):
        yield prefix.rstrip("."), len(value)
    elif isinstance(value, bool) or value is None or isinstance(value, (int, float, str)):
        yield prefix.rstrip("."), value


def _render_dashboard_html(dashboard: dict, data: dict) -> str:
    kpi_rows = "".join(
        f"<tr><th>{_esc(key)}</th><td>{_esc(val)}</td></tr>"
        for key, val in _flatten_scalars(dashboard)
    ) or '<tr><td colspan="2">אין נתונים עדיין</td></tr>'

    counts = "".join(
        f"<li>{_esc(table)}: {_esc(len(rows))}</li>"
        for table, rows in data.items()
        if isinstance(rows, list)
    )

    # שמות/כותרות אחרונים — תמיד escaped, כדי שטקסט משתמש לא יוזרק כ־HTML.
    recent_items = []
    for table, label_field in (("leads", "name"), ("clients", "name"),
                               ("projects", "title"), ("tasks", "title")):
        for row in (data.get(table) or [])[-5:]:
            if isinstance(row, dict) and row.get(label_field) is not None:
                recent_items.append(
                    f"<li>{_esc(table)} #{_esc(row.get('id'))}: {_esc(row.get(label_field))}"
                    f" ({_esc(row.get('status'))})</li>"
                )
    recent = "".join(recent_items) or "<li>אין רשומות עדיין</li>"

    return f"""<!DOCTYPE html>
<html lang="he" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SystemDesk Ops — דשבורד</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem;background:#f7f7f9;color:#1c1c22}}
main{{max-width:60rem;margin:auto}}section{{background:#fff;border:1px solid #ddd;
border-radius:.75rem;padding:1rem 1.25rem;margin-bottom:1rem}}
table{{border-collapse:collapse;width:100%}}th,td{{text-align:right;padding:.35rem .5rem;
border-bottom:1px solid #eee}}th{{color:#555;font-weight:600}}
</style>
</head>
<body>
<main>
<h1>SystemDesk Ops — דשבורד תפעול</h1>
<section><h2>מדדים</h2><table>{kpi_rows}</table></section>
<section><h2>רשומות לפי טבלה</h2><ul>{counts}</ul></section>
<section><h2>רשומות אחרונות</h2><ul>{recent}</ul></section>
<p>מערכת מקומית. הנתונים מוצגים כפי שהם במסד; אין כאן ייעוץ מס או חשבונאות.</p>
</main>
</body>
</html>"""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, db_path, token):
        self.db_path = db_path
        self.token = token or None
        self.store_lock = threading.Lock()
        # :memory: חייב חנות משותפת אחת, אחרת כל בקשה רואה מסד ריק חדש.
        self.shared_store = Store(db_path) if str(db_path) == ":memory:" else None
        super().__init__(address, _Handler)

    def server_close(self):
        if self.shared_store is not None:
            self.shared_store.close()
            self.shared_store = None
        super().server_close()


def create_server(db_path, host: str = "127.0.0.1", port: int = 0, token: str | None = None) -> ThreadingHTTPServer:
    """יוצר שרת HTTP (עוד לא מאזין בלולאה) ומאתחל את סכמת המסד."""
    if str(db_path) != ":memory:":
        store = Store(db_path)  # יצירת סכמה מראש; כשל כאן עדיף על כשל בבקשה ראשונה
        store.close()
    return _Server((host, port), db_path, token)


def serve(db_path, host: str = "127.0.0.1", port: int = 8000, token: str | None = None) -> None:
    """מריץ את השרת עד Ctrl+C."""
    server = create_server(db_path, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    print(f"SystemDesk Ops מאזין על http://{host}:{actual_port} (Ctrl+C לעצירה)")
    if not token:
        print("אזהרה: לא הוגדר token — מיועד לשימוש מקומי בלבד.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nהשרת נעצר.")
    finally:
        server.server_close()
