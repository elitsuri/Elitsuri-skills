"""TutorDesk Pro — שרת Web מקומי (stdlib בלבד).

ברירת מחדל: 127.0.0.1 בלבד. אין רשת חיצונית, אין משאבים חיצוניים בדשבורד.
כל ערך דינמי עובר html.escape. טוקן אופציונלי מגן על הדשבורד ועל כל נתיבי /api
(/health נשאר פתוח). הגנת CSRF/DNS-rebinding: POST/PATCH דורשים
Content-Type: application/json, ובקשה עם Host לא-מקומי נדחית בלי טוקן תקין.
"""

from __future__ import annotations

import hmac
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from .domain import TABLES, format_ils
from .errors import ConflictError, NotFoundError, ValidationError
from .services import kpis, overdue_payments, reminder_drafts, upcoming_lessons

MAX_BODY_BYTES = 1024 * 1024  # 1MB
TOKEN_HEADER = "X-TutorDesk-Token"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

_INT_FIELDS_SUFFIXES = ("_id", "_agorot")
_INT_FIELDS = {"total_sessions", "used_sessions", "duration_minutes", "score"}


def _esc(value) -> str:
    """Escape מלא לכל ערך דינמי שמוצג ב-HTML (כולל מרכאות)."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _money(agorot) -> str:
    try:
        return format_ils(int(agorot or 0))
    except (TypeError, ValueError):
        return _esc(agorot)


def _name_for(store, table: str, record_id) -> str:
    """שם תצוגה לרשומה מקושרת; ריק אם לא נמצא/לא נתון. לא מפיל דשבורד."""
    if record_id is None:
        return ""
    try:
        record = store.get(table, record_id)
    except Exception:  # noqa: BLE001 - תצוגה בלבד; חוסר שם אינו שגיאת דשבורד
        return ""
    return str(record.get("name") or "")


def render_dashboard(store) -> str:
    """דשבורד HTML עברית RTL מ-KPI ושיעורים קרובים, עם escape מלא."""
    data = kpis(store)
    lessons = upcoming_lessons(store, days=7)

    def card(label: str, value) -> str:
        return (
            '<section class="card">'
            f"<h2>{_esc(label)}</h2>"
            f'<p class="value">{_esc(value)}</p>'
            "</section>"
        )

    try:
        completion = f"{float(data.get('completion_rate') or 0) * 100:.1f}%"
    except (TypeError, ValueError):
        completion = "0.0%"

    cards = "".join(
        [
            card("תלמידים פעילים", data.get("students_active", 0)),
            card("מורים פעילים", data.get("tutors_active", 0)),
            card("שיעורים מתוכננים", data.get("lessons_scheduled", 0)),
            card("שיעורים שהושלמו", data.get("lessons_completed", 0)),
            card("אי־הגעות", data.get("lessons_no_show", 0)),
            card("שיעור השלמה", completion),
            card("הכנסות ששולמו", _money(data.get("revenue_paid_agorot", 0))),
            card("הכנסות ממתינות", _money(data.get("revenue_pending_agorot", 0))),
            card("הכנסות באיחור", _money(data.get("revenue_overdue_agorot", 0))),
            card("חבילות פעילות", data.get("packages_active", 0)),
            card("מפגשים שנותרו", data.get("sessions_remaining", 0)),
        ]
    )

    if lessons:
        rows = []
        for lesson in lessons:
            student = _name_for(store, "students", lesson.get("student_id"))
            tutor = _name_for(store, "tutors", lesson.get("tutor_id"))
            rows.append(
                "<tr>"
                f"<td>{_esc(lesson.get('starts_at'))}</td>"
                f"<td>{_esc(student or lesson.get('student_id'))}</td>"
                f"<td>{_esc(tutor or lesson.get('tutor_id'))}</td>"
                f"<td>{_esc(lesson.get('subject'))}</td>"
                f"<td>{_esc(lesson.get('duration_minutes'))}</td>"
                f"<td>{_esc(lesson.get('status'))}</td>"
                "</tr>"
            )
        lessons_html = (
            "<table><thead><tr>"
            "<th>מועד</th><th>תלמיד/ה</th><th>מורה</th>"
            "<th>מקצוע</th><th>דקות</th><th>סטטוס</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
        )
    else:
        lessons_html = "<p>אין שיעורים קרובים בשבעת הימים הבאים.</p>"

    return (
        "<!DOCTYPE html>\n"
        '<html lang="he" dir="rtl">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>TutorDesk Pro — דשבורד</title>\n"
        "<style>"
        "body{font-family:system-ui,Arial,sans-serif;margin:2rem;line-height:1.5;"
        "background:#f7f7f5;color:#1c1c1a}"
        ".cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:1rem}"
        ".card{background:#fff;border:1px solid #ddd;border-radius:12px;padding:1rem}"
        ".card h2{font-size:.95rem;margin:0;color:#555;font-weight:600}"
        ".value{font-size:1.6rem;margin:.35rem 0 0;font-weight:700}"
        "table{border-collapse:collapse;width:100%;background:#fff;margin-top:1rem}"
        "th,td{border:1px solid #ddd;padding:.5rem;text-align:right}"
        "th{background:#efefec}"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        "<h1>TutorDesk Pro — דשבורד</h1>\n"
        "<p>מערכת מקומית לניהול מרכז תגבור והוראה פרטית. הוראה וליווי בלבד.</p>\n"
        f'<div class="cards">{cards}</div>\n'
        "<h2>שיעורים קרובים (7 ימים)</h2>\n"
        f"{lessons_html}\n"
        "</body>\n"
        "</html>\n"
    )


def _coerce_filter_value(field: str, value: str):
    """המרת ערך query למספר כשמדובר בשדה מספרי ידוע; אחרת מחרוזת כמות שהיא."""
    if field in _INT_FIELDS or field.endswith(_INT_FIELDS_SUFFIXES):
        try:
            return int(value)
        except ValueError:
            return value  # store/domain ידווחו שגיאת ולידציה מסודרת
    return value


def make_handler(store, token=None):
    """מחזיר מחלקת handler הקשורה ל-store ולטוקן הנתונים."""

    class TutorDeskHandler(BaseHTTPRequestHandler):
        server_version = "TutorDeskPro/1.0"
        _store = store
        _token = token

        # --- תשתית תגובה -------------------------------------------------
        def log_message(self, format, *args):  # noqa: A002 - חתימת stdlib
            return  # שקט: לא מדפיסים לוגים עם נתוני משתמש

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'",
            )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_json(self, status: int, payload) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def _send_error_json(self, status: int, message) -> None:
            self._send_json(status, {"error": str(message)})

        def _has_valid_token(self) -> bool:
            """השוואת טוקן על bytes (utf-8) — טוקן לא-ASCII מחזיר False, לא שגיאה."""
            if not self._token:
                return False
            supplied = self.headers.get(TOKEN_HEADER) or ""
            # כותרות HTTP מפוענחות כ-latin-1; קידוד חזרה משחזר את בתי ה-utf-8
            # שהלקוח שלח, והטוקן המוגדר מקודד utf-8. כך אין TypeError על לא-ASCII.
            try:
                supplied_bytes = supplied.encode("latin-1")
            except UnicodeEncodeError:
                supplied_bytes = supplied.encode("utf-8")
            return hmac.compare_digest(
                supplied_bytes, str(self._token).encode("utf-8")
            )

        def _authorized(self) -> bool:
            if not self._token:
                return True
            return self._has_valid_token()

        def _host_is_local(self) -> bool:
            """האם כותרת Host מקומית (הגנת DNS-rebinding). חסרה = מקומית."""
            host = (self.headers.get("Host") or "").strip().lower()
            if not host:
                return True
            if host.startswith("["):  # [::1]:8000
                host = host[1:].split("]", 1)[0]
            else:
                host = host.split(":", 1)[0]
            return host.rstrip(".") in _LOCAL_HOSTS

        def _read_json_body(self):
            """קורא גוף JSON מוגבל ל-1MB. מחזיר dict, או None אחרי שליחת שגיאה."""
            # הגנת CSRF: טופס cross-site לא יכול לשלוח application/json בלי preflight.
            content_type = (self.headers.get("Content-Type") or "")
            media_type = content_type.split(";", 1)[0].strip().lower()
            if media_type != "application/json":
                self._send_error_json(
                    415, "Content-Type חייב להיות application/json"
                )
                return None
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                self._send_error_json(400, "חסר גוף בקשה (JSON)")
                return None
            try:
                length = int(raw_length)
            except ValueError:
                self._send_error_json(400, "Content-Length לא תקין")
                return None
            if length < 0:
                self._send_error_json(400, "Content-Length לא תקין")
                return None
            if length > MAX_BODY_BYTES:
                self._send_error_json(413, "גוף הבקשה גדול מ-1MB")
                return None
            raw = self.rfile.read(length) if length else b""
            if not raw:
                self._send_error_json(400, "חסר גוף בקשה (JSON)")
                return None
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_error_json(400, f"JSON לא תקין: {exc}")
                return None
            if not isinstance(payload, dict):
                self._send_error_json(400, "גוף הבקשה חייב להיות אובייקט JSON")
                return None
            return payload

        # --- ניתוב ---------------------------------------------------------
        def _dispatch(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            query = parse_qs(parsed.query)
            segments = [seg for seg in path.split("/") if seg != ""]

            try:
                if path in ("/", ""):
                    if self.command not in ("GET", "HEAD"):
                        return self._send_error_json(405, "Method Not Allowed")
                    # הדשבורד מציג שמות — כשהוגדר טוקן, גם הוא דורש אותו.
                    if not self._authorized():
                        return self._send_error_json(401, "נדרש טוקן תקין")
                    if not self._host_is_local() and not self._has_valid_token():
                        return self._send_error_json(
                            403, "Host לא-מקומי נדחה בלי טוקן תקין"
                        )
                    body = render_dashboard(self._store).encode("utf-8")
                    return self._send(200, body, "text/html; charset=utf-8")

                if path == "/health":
                    if self.command not in ("GET", "HEAD"):
                        return self._send_error_json(405, "Method Not Allowed")
                    return self._send_json(200, {"ok": True, "status": "ok"})

                # DNS-rebinding: Host זר (למשל דומיין שמצביע ל-127.0.0.1)
                # נדחה אלא אם סופק טוקן תקין.
                if not self._host_is_local() and not self._has_valid_token():
                    return self._send_error_json(
                        403, "Host לא-מקומי נדחה בלי טוקן תקין"
                    )

                if not segments or segments[0] != "api":
                    return self._send_error_json(404, "לא נמצא")

                if not self._authorized():
                    return self._send_error_json(401, "נדרש טוקן תקין")

                return self._dispatch_api(segments[1:], query)
            except ValidationError as exc:
                return self._send_error_json(400, exc)
            except NotFoundError as exc:
                return self._send_error_json(404, exc)
            except ConflictError as exc:
                return self._send_error_json(409, exc)
            except BrokenPipeError:
                return None
            except Exception as exc:  # noqa: BLE001 - גבול HTTP: לא מפילים שרת
                return self._send_error_json(500, f"שגיאה פנימית: {exc}")

        def _dispatch_api(self, parts, query) -> None:
            if not parts:
                return self._send_error_json(404, "לא נמצא")

            head = parts[0]

            if head == "kpis" and len(parts) == 1:
                if self.command != "GET":
                    return self._send_error_json(405, "Method Not Allowed")
                return self._send_json(200, kpis(self._store))

            if head == "reminders" and len(parts) == 1:
                if self.command != "GET":
                    return self._send_error_json(405, "Method Not Allowed")
                days = self._int_query(query, "days", 2)
                if days is None:
                    return None
                return self._send_json(200, reminder_drafts(self._store, days=days))

            if head == "overdue" and len(parts) == 1:
                if self.command != "GET":
                    return self._send_error_json(405, "Method Not Allowed")
                return self._send_json(200, overdue_payments(self._store))

            if head == "upcoming" and len(parts) == 1:
                if self.command != "GET":
                    return self._send_error_json(405, "Method Not Allowed")
                days = self._int_query(query, "days", 7)
                if days is None:
                    return None
                return self._send_json(
                    200, upcoming_lessons(self._store, days=days)
                )

            if head not in TABLES or len(parts) > 2:
                return self._send_error_json(404, "לא נמצא")

            table = head

            if len(parts) == 1:
                if self.command == "GET":
                    filters = {}
                    limit = 1000
                    for key, values in query.items():
                        if not values:
                            continue
                        if key == "limit":
                            parsed_limit = self._int_query(query, "limit", 1000)
                            if parsed_limit is None:
                                return None
                            limit = max(0, min(parsed_limit, 10000))
                        else:
                            filters[key] = _coerce_filter_value(key, values[0])
                    return self._send_json(
                        200,
                        self._store.list(
                            table, filters=filters or None, limit=limit
                        ),
                    )
                if self.command == "POST":
                    payload = self._read_json_body()
                    if payload is None:
                        return None
                    return self._send_json(201, self._store.add(table, payload))
                return self._send_error_json(405, "Method Not Allowed")

            # /api/<table>/<id>
            try:
                record_id = int(parts[1])
            except ValueError:
                return self._send_error_json(404, "לא נמצא")

            if self.command == "GET":
                return self._send_json(200, self._store.get(table, record_id))
            if self.command == "PATCH":
                payload = self._read_json_body()
                if payload is None:
                    return None
                return self._send_json(
                    200, self._store.update(table, record_id, payload)
                )
            if self.command == "DELETE":
                self._store.delete(table, record_id)
                return self._send_json(
                    200, {"deleted": True, "table": table, "id": record_id}
                )
            return self._send_error_json(405, "Method Not Allowed")

        def _int_query(self, query, name: str, default: int):
            values = query.get(name)
            if not values:
                return default
            try:
                value = int(values[0])
            except ValueError:
                self._send_error_json(400, f"הפרמטר {name} חייב להיות מספר שלם")
                return None
            if value < 0:
                self._send_error_json(400, f"הפרמטר {name} לא יכול להיות שלילי")
                return None
            return value

        do_GET = _dispatch
        do_HEAD = _dispatch
        do_POST = _dispatch
        do_PATCH = _dispatch
        do_DELETE = _dispatch
        do_PUT = _dispatch

    return TutorDeskHandler


def serve(store, host: str = "127.0.0.1", port: int = 8000, token=None):
    """מריץ שרת מקומי חוסם (ThreadingHTTPServer). ברירת מחדל: 127.0.0.1 בלבד."""
    handler = make_handler(store, token=token)
    server = ThreadingHTTPServer((host, int(port)), handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return server
