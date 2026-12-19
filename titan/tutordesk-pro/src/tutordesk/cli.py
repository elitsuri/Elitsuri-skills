"""TutorDesk Pro — ממשק שורת פקודה (stdlib בלבד).

פלט נתונים: JSON עם ensure_ascii=False. שגיאת ולידציה/משתמש: stderr ויציאה 2.
אין שליחת הודעות — reminders מחזיר טיוטות בלבד.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .domain import TABLES
from .errors import TutorDeskError, ValidationError
from .io_csv import export_csv, import_csv
from .reports import dashboard_md, finance_md, parent_report_md
from .services import (
    cancel_lesson,
    complete_lesson,
    kpis,
    overdue_payments,
    package_balance,
    record_payment,
    reminder_drafts,
    schedule_lesson,
    seed_demo,
    upcoming_lessons,
)
from .store import Store
from .web import serve as serve_web

_INT_FIELDS_SUFFIXES = ("_id", "_agorot")
_INT_FIELDS = {"total_sessions", "used_sessions", "duration_minutes", "score"}


def _print_json(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _parse_json_object(text: str, flag: str = "--json") -> dict:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"{flag} אינו JSON תקין: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValidationError(f"{flag} חייב להיות אובייקט JSON")
    return payload


def _parse_filters(items) -> dict:
    filters = {}
    for item in items or []:
        if "=" not in item:
            raise ValidationError(f"מסנן חייב להיות בצורת key=value: {item!r}")
        key, _, value = item.partition("=")
        key = key.strip()
        if not key:
            raise ValidationError(f"מסנן חייב להיות בצורת key=value: {item!r}")
        if key in _INT_FIELDS or key.endswith(_INT_FIELDS_SUFFIXES):
            try:
                filters[key] = int(value)
                continue
            except ValueError:
                pass  # store/domain ידווחו שגיאת ולידציה מסודרת
        filters[key] = value
    return filters


def _emit_text(text: str, out) -> None:
    """כותב טקסט ל-stdout, או לקובץ ומדווח JSON על הנתיב."""
    if out:
        Path(out).write_text(text, encoding="utf-8")
        _print_json({"ok": True, "out": str(out)})
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _add_db_arg(parser) -> None:
    # מאפשר גם `tutordesk --db X init` וגם `tutordesk init --db X`.
    parser.add_argument(
        "--db", dest="db_sub", default=None, metavar="PATH",
        help="נתיב קובץ SQLite (ברירת מחדל: tutordesk.db)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tutordesk",
        description="TutorDesk Pro — ניהול מקומי של מרכז תגבור והוראה פרטית",
    )
    parser.add_argument(
        "--db", dest="db", default="tutordesk.db", metavar="PATH",
        help="נתיב קובץ SQLite (ברירת מחדל: tutordesk.db)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, help_text):
        p = sub.add_parser(name, help=help_text)
        _add_db_arg(p)
        return p

    cmd("init", "יצירת/פתיחת מסד הנתונים")
    cmd("seed-demo", "הוספת נתוני דמו מסומנים")

    p = cmd("add", "הוספת רשומה")
    p.add_argument("table", choices=TABLES)
    p.add_argument("--json", required=True, help="אובייקט JSON של השדות")

    p = cmd("list", "רשימת רשומות")
    p.add_argument("table", choices=TABLES)
    p.add_argument(
        "--filter", dest="filters", action="append", default=[],
        metavar="key=value", help="מסנן שוויון (ניתן לחזור)",
    )

    p = cmd("get", "שליפת רשומה לפי מזהה")
    p.add_argument("table", choices=TABLES)
    p.add_argument("id", type=int)

    p = cmd("update", "עדכון רשומה")
    p.add_argument("table", choices=TABLES)
    p.add_argument("id", type=int)
    p.add_argument("--json", required=True, help="אובייקט JSON של שדות לעדכון")

    p = cmd("delete", "מחיקת רשומה")
    p.add_argument("table", choices=TABLES)
    p.add_argument("id", type=int)

    p = cmd("schedule", "קביעת שיעור (עם בדיקת קונפליקט)")
    p.add_argument("--json", required=True, help="אובייקט JSON של השיעור")
    p.add_argument("--allow-conflict", action="store_true",
                   help="אפשר חפיפת זמן לאותו מורה")

    p = cmd("complete", "סימון שיעור כהושלם")
    p.add_argument("id", type=int)
    p.add_argument("--topic", default=None)
    p.add_argument("--homework", default=None)

    p = cmd("cancel", "ביטול שיעור")
    p.add_argument("id", type=int)
    p.add_argument(
        "--status", default="cancelled",
        choices=("cancelled", "no_show", "rescheduled"),
    )

    p = cmd("balance", "יתרת חבילת מפגשים")
    p.add_argument("package_id", type=int)

    p = cmd("pay", "סימון תשלום כשולם")
    p.add_argument("payment_id", type=int)
    p.add_argument("--method", default=None)

    cmd("overdue", "תשלומים באיחור")

    p = cmd("upcoming", "שיעורים קרובים")
    p.add_argument("--days", type=int, default=7)

    cmd("kpis", "מדדי ביצוע")

    p = cmd("dashboard", "דשבורד Markdown בעברית")
    p.add_argument("--out", default=None, metavar="FILE")

    p = cmd("parent-report", "דוח התקדמות להורה (Markdown)")
    p.add_argument("student_id", type=int)
    p.add_argument("--out", default=None, metavar="FILE")

    p = cmd("finance", "דוח כספים (Markdown)")
    p.add_argument("--out", default=None, metavar="FILE")

    p = cmd("reminders", "טיוטות תזכורת בעברית (לא נשלח דבר)")
    p.add_argument("--days", type=int, default=2)

    p = cmd("export", "ייצוא כל הנתונים ל-JSON")
    p.add_argument("--out", default=None, metavar="FILE")

    p = cmd("import", "ייבוא נתונים מ-JSON")
    p.add_argument("file")
    p.add_argument("--replace", action="store_true",
                   help="מחיקת נתונים קיימים לפני הייבוא")

    p = cmd("export-csv", "ייצוא טבלה ל-CSV")
    p.add_argument("table", choices=TABLES)
    p.add_argument("--out", default=None, metavar="FILE")

    p = cmd("import-csv", "ייבוא טבלה מ-CSV")
    p.add_argument("table", choices=TABLES)
    p.add_argument("file")
    p.add_argument("--dry-run", action="store_true", help="בדיקה בלבד, בלי כתיבה")

    p = cmd("backup", "גיבוי מסד הנתונים")
    p.add_argument("dest")

    p = cmd("serve", "הרצת שרת Web מקומי")
    p.add_argument("--host", default="127.0.0.1",
                   help="כתובת האזנה (ברירת מחדל: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument(
        "--token-env", default=None, metavar="ENV_VAR",
        help="שם משתנה סביבה שמכיל טוקן לדשבורד ול-/api",
    )

    return parser


def _run(store: Store, args) -> int:
    command = args.command

    if command == "init":
        _print_json({"ok": True, "db": args.db_path, "counts": store.counts()})
    elif command == "seed-demo":
        _print_json(seed_demo(store))
    elif command == "add":
        _print_json(store.add(args.table, _parse_json_object(args.json)))
    elif command == "list":
        _print_json(
            store.list(args.table, filters=_parse_filters(args.filters) or None)
        )
    elif command == "get":
        _print_json(store.get(args.table, args.id))
    elif command == "update":
        _print_json(
            store.update(args.table, args.id, _parse_json_object(args.json))
        )
    elif command == "delete":
        store.delete(args.table, args.id)
        _print_json({"deleted": True, "table": args.table, "id": args.id})
    elif command == "schedule":
        _print_json(
            schedule_lesson(
                store,
                _parse_json_object(args.json),
                allow_conflict=args.allow_conflict,
            )
        )
    elif command == "complete":
        _print_json(
            complete_lesson(
                store, args.id, topic=args.topic, homework=args.homework
            )
        )
    elif command == "cancel":
        _print_json(cancel_lesson(store, args.id, status=args.status))
    elif command == "balance":
        _print_json(package_balance(store, args.package_id))
    elif command == "pay":
        _print_json(record_payment(store, args.payment_id, method=args.method))
    elif command == "overdue":
        _print_json(overdue_payments(store))
    elif command == "upcoming":
        if args.days < 0:
            raise ValidationError("--days לא יכול להיות שלילי")
        _print_json(upcoming_lessons(store, days=args.days))
    elif command == "kpis":
        _print_json(kpis(store))
    elif command == "dashboard":
        _emit_text(dashboard_md(store), args.out)
    elif command == "parent-report":
        _emit_text(parent_report_md(store, args.student_id), args.out)
    elif command == "finance":
        _emit_text(finance_md(store), args.out)
    elif command == "reminders":
        if args.days < 0:
            raise ValidationError("--days לא יכול להיות שלילי")
        _print_json(reminder_drafts(store, days=args.days))
    elif command == "export":
        data = store.export_all()
        if args.out:
            Path(args.out).write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            _print_json({"ok": True, "out": str(args.out)})
        else:
            _print_json(data)
    elif command == "import":
        try:
            text = Path(args.file).read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise ValidationError(f"לא ניתן לקרוא קובץ ייבוא: {exc}") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"קובץ הייבוא אינו JSON תקין: {exc}") from exc
        if not isinstance(data, dict):
            raise ValidationError("קובץ הייבוא חייב להיות אובייקט JSON של טבלאות")
        _print_json(store.import_all(data, replace=args.replace))
    elif command == "export-csv":
        _emit_text(export_csv(store, args.table), args.out)
    elif command == "import-csv":
        try:
            text = Path(args.file).read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise ValidationError(f"לא ניתן לקרוא קובץ CSV: {exc}") from exc
        _print_json(
            import_csv(store, args.table, text, dry_run=args.dry_run)
        )
    elif command == "backup":
        _print_json({"ok": True, "backup": store.backup(args.dest)})
    elif command == "serve":
        token = None
        if args.token_env:
            token = os.environ.get(args.token_env)
            if not token:
                raise ValidationError(
                    f"משתנה הסביבה {args.token_env} ריק או לא קיים"
                )
        host = str(args.host or "").strip().lower().strip("[]").rstrip(".")
        if host not in ("localhost", "127.0.0.1", "::1") and not token:
            raise ValidationError(
                "סירוב להפעיל שרת על host לא-מקומי "
                f"({args.host}) בלי טוקן; הגדירו --token-env עם טוקן לא-ריק"
            )
        if not (0 <= args.port <= 65535):
            raise ValidationError("--port חייב להיות בין 0 ל-65535")
        print(
            f"TutorDesk Pro: http://{args.host}:{args.port}/ (Ctrl+C לעצירה)",
            file=sys.stderr,
        )
        serve_web(store, host=args.host, port=args.port, token=token)
    else:  # pragma: no cover - argparse מגביל לפקודות ידועות
        raise ValidationError(f"פקודה לא מוכרת: {command}")
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.db_path = getattr(args, "db_sub", None) or args.db
    try:
        store = Store(args.db_path)
    except Exception as exc:  # noqa: BLE001 - גבול CLI
        print(f"שגיאה: לא ניתן לפתוח מסד נתונים: {exc}", file=sys.stderr)
        return 2
    try:
        return _run(store, args)
    except ValidationError as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 2
    except TutorDeskError as exc:
        # NotFound/Conflict הן שגיאות משתמש, לא קריסת תוכנית.
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
    except OSError as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 2
    finally:
        try:
            store.close()
        except Exception:  # noqa: BLE001 - סגירה לא צריכה להפיל יציאה תקינה
            pass


if __name__ == "__main__":
    raise SystemExit(main())
