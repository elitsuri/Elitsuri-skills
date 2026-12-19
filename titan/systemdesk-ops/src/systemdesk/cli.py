"""SystemDesk Ops — ממשק שורת פקודה.

מפתחות JSON באנגלית, הודעות בעברית. קוד יציאה 0 בהצלחה, 2 בשגיאת
ולידציה/קלט/רשומה חסרה. אין שליחת הודעות ואין רשת חיצונית.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

from .errors import NotFoundError, ValidationError
from .store import Store

DEFAULT_DB = "systemdesk.db"
DEFAULT_TOKEN_ENV = "SYSTEMDESK_TOKEN"
DEMO_MARK = "[דמו]"


class _Parser(argparse.ArgumentParser):
    """argparse שלא זורק SystemExit מתוך main — מחזיר קוד יציאה במקום."""

    def error(self, message):  # noqa: D102
        raise _UsageError(message)


class _UsageError(Exception):
    pass


def _print_json(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _fail(message: str) -> int:
    print(json.dumps({"error": message}, ensure_ascii=False), file=sys.stderr)
    return 2


def _parse_json_arg(text: str) -> dict:
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValidationError("--json אינו JSON תקין") from exc
    if not isinstance(data, dict):
        raise ValidationError("--json חייב להיות אובייקט JSON")
    return data


_INT64_MAX = 9_223_372_036_854_775_807


def _port_arg(text: str) -> int:
    """פורט תקין בלבד; אחרת שגיאת שימוש בעברית (קוד 2, בלי traceback)."""
    if not isinstance(text, str) or not text.strip().isdigit() \
            or not text.strip().isascii():
        raise argparse.ArgumentTypeError(
            "פורט חייב להיות מספר שלם בין 0 ל־65535")
    try:
        port = int(text.strip(), 10)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(
            "פורט חייב להיות מספר שלם בין 0 ל־65535") from None
    if not 0 <= port <= 65_535:
        raise argparse.ArgumentTypeError(
            "פורט חייב להיות מספר שלם בין 0 ל־65535")
    return port


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="systemdesk", description="SystemDesk Ops — מערכת תפעול עסקית מקומית")
    parser.add_argument("--db", default=None, help=f"נתיב מסד הנתונים (ברירת מחדל: {DEFAULT_DB})")
    sub = parser.add_subparsers(dest="command")

    def add_cmd(name: str, help_text: str):
        cmd = sub.add_parser(name, help=help_text)
        # SUPPRESS: בלי זה ברירת המחדל של תת־הפקודה דורסת --db גלובלי שלפניה.
        cmd.add_argument("--db", default=argparse.SUPPRESS, help="נתיב מסד הנתונים")
        return cmd

    add_cmd("init", "אתחול מסד הנתונים")

    p = add_cmd("add", "הוספת רשומה")
    p.add_argument("table")
    p.add_argument("--json", required=True, help="אובייקט JSON של הרשומה")

    p = add_cmd("list", "רשימת רשומות בטבלה")
    p.add_argument("table")
    p.add_argument("--limit", type=int, default=None)

    p = add_cmd("get", "שליפת רשומה")
    p.add_argument("table")
    p.add_argument("id", type=int)

    p = add_cmd("update", "עדכון רשומה")
    p.add_argument("table")
    p.add_argument("id", type=int)
    p.add_argument("--json", required=True, help="אובייקט JSON עם השדות לעדכון")

    p = add_cmd("delete", "מחיקת רשומה")
    p.add_argument("table")
    p.add_argument("id", type=int)

    add_cmd("dashboard", "דשבורד KPI כ־JSON")

    p = add_cmd("report", "דוח KPI ב־Markdown")
    p.add_argument("--out", default=None, help="כתיבה לקובץ במקום למסך")

    add_cmd("due", "לידים שהגיע זמן הפולואפ שלהם")
    add_cmd("alerts", "התראות אוטומציות")

    p = add_cmd("export", "ייצוא כל הנתונים ל־JSON")
    p.add_argument("--out", default=None, help="כתיבה לקובץ במקום למסך")

    p = add_cmd("import", "ייבוא נתונים מקובץ JSON")
    p.add_argument("file")
    p.add_argument("--replace", action="store_true", help="החלפת הנתונים הקיימים")

    p = add_cmd("backup", "גיבוי המסד")
    p.add_argument("dest")

    add_cmd("seed-demo", "הזנת נתוני דמו מסומנים בלבד")

    p = add_cmd("serve", "הרצת שרת Web מקומי")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=_port_arg, default=8000)
    p.add_argument("--token-env", default=DEFAULT_TOKEN_ENV,
                   help="שם משתנה הסביבה שממנו נקרא ה־token")
    return parser


def _seed_demo(store: Store) -> dict:
    """נתוני דמו מסומנים בלבד, בלי פרטים אישיים; ריצה חוזרת לא מכפילה."""
    existing = [row for row in store.list("leads")
                if str(row.get("name", "")).startswith(DEMO_MARK)]
    if existing:
        return {"ok": True, "seeded": False,
                "message": "נתוני דמו כבר קיימים, לא נוספו כפילויות"}

    now = datetime.now(timezone.utc)

    def iso(delta: timedelta) -> str:
        return (now + delta).isoformat()

    note = "נתוני דמו בלבד — לא לקוח אמיתי"
    counts: dict[str, int] = {}

    def add(table: str, data: dict) -> dict:
        record = store.add(table, data)
        counts[table] = counts.get(table, 0) + 1
        return record

    lead = add("leads", {
        "name": f"{DEMO_MARK} עסק לדוגמה", "business_type": "קמעונאות",
        "track": "business", "source": "demo", "status": "qualified",
        "interest": 70, "budget_ils": 4000, "last_contact_at": iso(timedelta(days=-3)),
        "followups": 1, "next_followup_at": iso(timedelta(days=-1)), "notes": note,
    })
    add("leads", {
        "name": f"{DEMO_MARK} סטודנט לדוגמה", "track": "student", "source": "demo",
        "status": "new", "interest": 50, "budget_ils": 600, "notes": note,
    })
    client = add("clients", {
        "name": f"{DEMO_MARK} לקוח לדוגמה", "track": "business", "status": "active",
        "monthly_value_ils": 1500, "started_at": iso(timedelta(days=-30)), "notes": note,
    })
    project = add("projects", {
        "client_id": client["id"], "title": f"{DEMO_MARK} אוטומציית לידים",
        "status": "build", "value_ils": 6000, "due_at": iso(timedelta(days=14)),
        "progress": 40,
    })
    add("tasks", {
        "title": f"{DEMO_MARK} חיבור טופס ל־CRM", "project_id": project["id"],
        "assignee": "demo", "status": "doing", "priority": "high",
        "due_at": iso(timedelta(days=3)),
    })
    add("tasks", {
        "title": f"{DEMO_MARK} בדיקת התראות", "project_id": project["id"],
        "assignee": "demo", "status": "todo", "priority": "normal",
        "due_at": iso(timedelta(days=7)),
    })
    quote = add("quotes", {
        "client_id": client["id"], "lead_id": lead["id"],
        "title": f"{DEMO_MARK} הצעת אוטומציה", "amount_ils": 6000, "status": "sent",
        "valid_until": iso(timedelta(days=10)), "probability": 60,
    })
    add("payments", {
        "client_id": client["id"], "quote_id": quote["id"], "amount_ils": 1500,
        "status": "paid", "due_at": iso(timedelta(days=-5)),
        "paid_at": iso(timedelta(days=-4)), "method": "demo",
    })
    add("payments", {
        "client_id": client["id"], "quote_id": quote["id"], "amount_ils": 1500,
        "status": "pending", "due_at": iso(timedelta(days=5)), "method": "demo",
    })
    automation = add("automations", {
        "name": f"{DEMO_MARK} סנכרון לידים", "client_id": client["id"],
        "platform": "demo", "status": "active",
        "last_run_at": iso(timedelta(hours=-1)),
        "last_success_at": iso(timedelta(hours=-1)),
        "expected_interval_hours": 6, "sla_hours": 12,
    })
    add("automation_runs", {
        "automation_id": automation["id"], "status": "success",
        "started_at": iso(timedelta(hours=-1)),
        "finished_at": iso(timedelta(hours=-1, minutes=2)),
    })
    add("content_items", {
        "title": f"{DEMO_MARK} סרטון הדגמה", "channel": "demo", "status": "draft",
        "scheduled_at": iso(timedelta(days=2)), "leads_generated": 0,
    })
    add("tutoring_sessions", {
        "student_alias": f"{DEMO_MARK} תלמיד", "subject": "Python",
        "status": "scheduled", "starts_at": iso(timedelta(days=1)),
        "duration_min": 60, "price_ils": 180, "paid": 0,
    })
    return {"ok": True, "seeded": True, "counts": counts,
            "message": "נוספו נתוני דמו מסומנים בלבד"}


def main(argv=None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except _UsageError as exc:
        # הודעת argparse עצמה באנגלית; למשתמש מחזירים עברית בלבד.
        if "--port" in str(exc) or "פורט" in str(exc):
            return _fail("פורט לא תקין: חייב להיות מספר שלם בין 0 ל־65535")
        return _fail("שגיאת שימוש: בדקו את הפקודה והארגומנטים (לפרטים: --help)")
    except SystemExit as exc:  # --help
        return int(exc.code or 0)

    if not args.command:
        parser.print_help(sys.stderr)
        return 2

    db_path = getattr(args, "db", None) or DEFAULT_DB

    if args.command == "serve":
        from . import web  # ייבוא מקומי: שאר הפקודות לא תלויות בשרת

        if not isinstance(args.port, int) or isinstance(args.port, bool) \
                or not 0 <= args.port <= 65_535:
            return _fail("פורט לא תקין: חייב להיות מספר שלם בין 0 ל־65535")
        if not args.host or not str(args.host).strip():
            return _fail("כתובת מארח לא תקינה")
        token = os.environ.get(args.token_env) or None
        try:
            web.serve(db_path, host=args.host, port=args.port, token=token)
        except sqlite3.Error:
            return _fail("שגיאת מסד נתונים: לא ניתן להריץ את השרת")
        except (OverflowError, ValueError):
            return _fail("פורט או כתובת מארח לא תקינים")
        except OSError:
            return _fail("לא ניתן להריץ שרת: בדקו שהפורט פנוי ושהכתובת תקינה")
        return 0

    try:
        with Store(db_path) as store:
            return _run(store, db_path, args)
    except ValidationError as exc:
        return _fail(str(exc)[:500] or "שגיאת ולידציה")
    except NotFoundError:
        return _fail("הרשומה לא נמצאה")
    except FileNotFoundError as exc:
        return _fail(f"הקובץ לא נמצא: {exc.filename or ''}".strip())
    except sqlite3.Error:
        return _fail("שגיאת מסד נתונים: בדקו שהמסד תקין ונגיש")
    except OverflowError:
        return _fail("ערך מספרי גדול מדי")
    except UnicodeDecodeError:
        return _fail("הקובץ אינו טקסט תקין בקידוד UTF-8")
    except RecursionError:
        return _fail("הקלט מקונן מדי")
    except OSError:
        return _fail("שגיאת קובץ או מסד נתונים: בדקו שהנתיב תקין ונגיש")


def _run(store: Store, db_path: str, args) -> int:
    cmd = args.command
    record_id = getattr(args, "id", None)
    if isinstance(record_id, int) and abs(record_id) > _INT64_MAX:
        raise ValidationError("מזהה הרשומה גדול מדי")

    if cmd == "init":
        _print_json({"ok": True, "db": db_path, "message": "המסד אותחל"})
    elif cmd == "add":
        _print_json(store.add(args.table, _parse_json_arg(args.json)))
    elif cmd == "list":
        if args.limit is not None and args.limit < 0:
            raise ValidationError("--limit לא יכול להיות שלילי")
        if args.limit is not None and args.limit > _INT64_MAX:
            raise ValidationError("--limit גדול מדי")
        _print_json(store.list(args.table, limit=args.limit))
    elif cmd == "get":
        _print_json(store.get(args.table, args.id))
    elif cmd == "update":
        _print_json(store.update(args.table, args.id, _parse_json_arg(args.json)))
    elif cmd == "delete":
        if not store.delete(args.table, args.id):
            raise NotFoundError(args.id)
        _print_json({"ok": True, "deleted": True, "id": args.id,
                     "message": "הרשומה נמחקה"})
    elif cmd == "dashboard":
        from . import reports

        _print_json(reports.dashboard_dict(store.all_data()))
    elif cmd == "report":
        from . import reports

        text = reports.kpi_report(store.all_data())
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text)
            _print_json({"ok": True, "out": args.out, "message": "הדוח נכתב"})
        else:
            print(text)
    elif cmd == "due":
        from . import pipeline

        _print_json(pipeline.due_followups(store.list("leads")))
    elif cmd == "alerts":
        from . import ops

        _print_json(ops.automation_alerts(
            store.list("automations"), store.list("automation_runs")))
    elif cmd == "export":
        text = store.export_json()
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text)
            _print_json({"ok": True, "out": args.out, "message": "הייצוא נכתב"})
        else:
            print(text)
    elif cmd == "import":
        with open(args.file, encoding="utf-8") as fh:
            counts = store.import_json(fh.read(), replace=args.replace)
        _print_json({"ok": True, "counts": counts, "message": "הייבוא הושלם"})
    elif cmd == "backup":
        path = store.backup(args.dest)
        _print_json({"ok": True, "path": path, "message": "הגיבוי נוצר"})
    elif cmd == "seed-demo":
        _print_json(_seed_demo(store))
    else:  # לא אמור לקרות — argparse מגביל לפקודות מוכרות
        return _fail(f"פקודה לא מוכרת: {cmd}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
