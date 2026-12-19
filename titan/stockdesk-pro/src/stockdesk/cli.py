"""StockDesk Pro Command Line Interface (CLI).

Principles:
- Global flag ``--db PATH`` before the command (also accepted after it, for convenience).
- Data commands print JSON (``ensure_ascii=False``) to stdout.
- Domain error (``StockDeskError``) -> Hebrew message to stderr and exit code 1.
- Invalid JSON / malformed JSON structure -> exit code 2.
- Never print a traceback to the user.
- Money is always in agorot (int); quantities are integers.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .errors import StockDeskError

DEFAULT_DB = "stockdesk.db"


class _BadJson(Exception):
    """Invalid JSON or unexpected structure — exit code 2."""


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _parse_json(text: str, what: str = "JSON") -> Any:
    try:
        return json.loads(text)
    except (ValueError, TypeError) as exc:
        # Includes JSONDecodeError as well as the huge number conversion limit.
        raise _BadJson(f"{what} לא תקף: {exc}") from exc


def _parse_json_object(text: str, what: str = "JSON") -> dict:
    data = _parse_json(text, what)
    if not isinstance(data, dict):
        raise _BadJson(f"{what} חייב להיות אובייקט JSON ({{...}}).")
    return data


def _open_store(db_path: str):
    """Opens Store, creates parent directory if needed, and ensures schema (idempotent)."""
    from .store import Store

    if db_path != ":memory:":
        parent = Path(db_path).expanduser().parent
        if str(parent) not in ("", "."):
            try:
                parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StockDeskError(
                    f"לא ניתן ליצור את תיקיית מסד הנתונים '{parent}': {exc}"
                ) from exc
    store = Store(db_path)
    store.init_schema()
    return store


def _extract_db(argv: list[str]) -> tuple[str, list[str]]:
    """Extracts ``--db PATH`` / ``--db=PATH`` from anywhere in the command line."""
    db = os.environ.get("STOCKDESK_DB") or DEFAULT_DB
    rest: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--db":
            if i + 1 >= len(argv):
                raise _BadJson("חסר ערך לדגל --db.")
            db = argv[i + 1]
            i += 2
        elif arg.startswith("--db="):
            db = arg[len("--db="):]
            if not db:
                raise _BadJson("חסר ערך לדגל --db.")
            i += 1
        else:
            rest.append(arg)
            i += 1
    return db, rest


def _write_out(text: str, out: str | None, db: str | None = None) -> int:
    """Writes text to a file (with a JSON summary) or to stdout.

    ``--out`` pointing to the DB file itself is rejected — otherwise a report/export
    would overwrite the database.
    """
    if out:
        path = Path(out).expanduser()
        if db and db != ":memory:":
            db_path = Path(db).expanduser()
            same = path.resolve() == db_path.resolve()
            if not same and path.exists() and db_path.exists():
                try:
                    same = os.path.samefile(path, db_path)
                except OSError:
                    same = False
            if same:
                raise StockDeskError(
                    "הקובץ ב־--out הוא קובץ מסד הנתונים עצמו — "
                    "בחרו נתיב אחר כדי לא לדרוס את המסד."
                )
        if str(path.parent) not in ("", "."):
            path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        _print_json({"ok": True, "out": str(path), "bytes": len(text.encode("utf-8"))})
    else:
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


def _with_on_hand(store: Any, product: dict) -> dict:
    result = dict(product)
    if "on_hand" not in result and result.get("id") is not None:
        try:
            result["on_hand"] = store.on_hand(int(result["id"]))
        except Exception:
            pass
    return result


def _print_rows(rows: list[dict], title: str) -> None:
    """Short human-readable output in Hebrew when --json was not requested."""
    print(title)
    if not rows:
        print("  (אין רשומות)")
        return
    for row in rows:
        parts = [f"{key}={value}" for key, value in row.items() if value not in (None, "")]
        print("  " + " | ".join(parts))


# --------------------------------------------------------------------------
# Building the parser
# --------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stockdesk",
        description="StockDesk Pro — ניהול מלאי, ספקים והזמנות רכש (מקומי, עברית). "
                    "דגל גלובלי: --db PATH לפני הפקודה. כסף באגורות.",
    )
    parser.add_argument("--version", action="version",
                        version=f"StockDesk Pro {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="פקודה")

    sub.add_parser("init", help="יצירת מסד הנתונים והסכמה")
    sub.add_parser("seed-demo", help='זריעת נתוני דמו (מסומנים "דמו —"), אידמפוטנטי')

    p = sub.add_parser("add-supplier", help="הוספת ספק מ־JSON")
    p.add_argument("--json", required=True, dest="json_text",
                   help='למשל: {"name":"ספק","lead_time_days":7}')

    p = sub.add_parser("add-product", help="הוספת מוצר מ־JSON (מחירים באגורות)")
    p.add_argument("--json", required=True, dest="json_text",
                   help='למשל: {"sku":"ABC-1","name":"מוצר","cost_agorot":500,"price_agorot":900}')

    p = sub.add_parser("list", help="רשימות: suppliers|products|pos|movements")
    p.add_argument("kind", choices=["suppliers", "products", "pos", "movements"])
    p.add_argument("--json", action="store_true", dest="as_json", help="פלט JSON")
    p.add_argument("--active-only", action="store_true",
                   help="למוצרים בלבד: רק פעילים")
    p.add_argument("--status", default=None, help="להזמנות רכש: סינון לפי סטטוס")
    p.add_argument("--product", type=int, default=None,
                   help="לתנועות: סינון לפי מזהה מוצר")
    p.add_argument("--limit", type=int, default=100, help="לתנועות: מקסימום שורות")

    p = sub.add_parser("show", help="הצגת product|po (או supplier) לפי מזהה")
    p.add_argument("kind", choices=["product", "po", "supplier"])
    p.add_argument("id", type=int)

    p = sub.add_parser("move", help="תנועת מלאי ידנית (qty הוא דלתא, יכול להיות שלילי)")
    p.add_argument("--product", type=int, required=True)
    p.add_argument("--kind", required=True,
                   help="purchase|sale|adjustment|return|damage|count")
    p.add_argument("--qty", type=int, required=True, help="דלתא כמות (לא אפס)")
    p.add_argument("--unit-cost-agorot", type=int, default=0)
    p.add_argument("--ref", default="")
    p.add_argument("--note", default="")

    p = sub.add_parser("sale", help="רישום מכירה (מוריד מהמלאי)")
    p.add_argument("--product", type=int, required=True)
    p.add_argument("--qty", type=int, required=True)
    p.add_argument("--ref", default="")

    p = sub.add_parser("adjust", help="התאמת מלאי לכמות נתונה (ספירה)")
    p.add_argument("--product", type=int, required=True)
    p.add_argument("--to", type=int, required=True, dest="to_qty")
    p.add_argument("--note", default="")

    p = sub.add_parser("create-po", help="יצירת הזמנת רכש (טיוטה) מ־JSON")
    p.add_argument("--json", required=True, dest="json_text",
                   help='{"supplier_id":1,"items":[{"product_id":1,"qty_ordered":10,'
                        '"unit_cost_agorot":500}],"expected_date":"2026-12-31","note":""}')

    for name, help_text in (("send-po", "שליחת הזמנת רכש (draft -> sent)"),
                            ("cancel-po", "ביטול הזמנת רכש")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("id", type=int)

    p = sub.add_parser("receive-po", help="קבלת סחורה להזמנת רכש (בלי --json = כל היתרה)")
    p.add_argument("id", type=int)
    p.add_argument("--json", default=None, dest="json_text",
                   help='מפת כמויות שהתקבלו כעת: {"<product_id>": qty}')

    sub.add_parser("low-stock", help="מוצרים במלאי נמוך וכמות מוצעת להזמנה (JSON)")
    sub.add_parser("reorder-plan", help="תוכנית הזמנה מקובצת לפי ספק (JSON)")
    sub.add_parser("valuation", help="שווי מלאי בעלות ובמחיר מכירה (JSON)")

    p = sub.add_parser("dead-stock", help="מלאי מת: בלי מכירה בימים האחרונים (JSON)")
    p.add_argument("--days", type=int, default=90)

    p = sub.add_parser("dashboard", help="דשבורד Markdown בעברית")
    p.add_argument("--out", default=None, help="כתיבה לקובץ במקום למסך")

    p = sub.add_parser("po-doc", help="מסמך הזמנת רכש Markdown (להדפסה/שליחה ידנית)")
    p.add_argument("id", type=int)
    p.add_argument("--out", default=None, help="כתיבה לקובץ במקום למסך")

    p = sub.add_parser("export", help="ייצוא CSV: products|suppliers|movements")
    p.add_argument("kind", choices=["products", "suppliers", "movements"])
    p.add_argument("--out", default=None, help="כתיבה לקובץ במקום למסך")

    p = sub.add_parser("import", help="ייבוא CSV: products|suppliers (upsert)")
    p.add_argument("kind", choices=["products", "suppliers"])
    p.add_argument("file", help="נתיב לקובץ CSV")

    p = sub.add_parser("serve", help="שרת אינטרנט מקומי (ברירת מחדל 127.0.0.1 בלבד)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--token", default=None,
                   help="טוקן גישה; חובה כשה־host אינו loopback. "
                        "מומלץ דרך משתנה הסביבה STOCKDESK_TOKEN "
                        "(argv נראה ב־ps); --token קיים לנוחות בלבד")
    p.add_argument("--allowed-hosts", default=None, dest="allowed_hosts",
                   help="רשימת Host מותרים מופרדת בפסיקים (נגד DNS "
                        "rebinding ב־bind לרשת); ברירת מחדל: "
                        "STOCKDESK_ALLOWED_HOSTS")

    return parser


# --------------------------------------------------------------------------
# Executing commands
# --------------------------------------------------------------------------

def _run_serve(db: str, args: argparse.Namespace) -> int:
    from . import web

    token = args.token if args.token else (os.environ.get("STOCKDESK_TOKEN") or None)
    if isinstance(args.port, bool) or not 0 <= args.port <= 65535:
        raise StockDeskError(
            f"פורט לא תקין: {args.port} (מותר 0 עד 65535).")
    host = (args.host or "").strip()
    is_loopback = host in ("localhost", "::1") or host.startswith("127.")
    if not is_loopback and not token:
        raise ValueError(
            "סירוב לחשוף את StockDesk Pro לרשת: host שאינו loopback "
            "מחייב טוקן (--token או STOCKDESK_TOKEN).")
    # Ensure the database exists before the server starts.
    store = _open_store(db)
    store.close()

    serve = getattr(web, "serve", None)
    if serve is None:
        raise StockDeskError("מודול השרת (web) אינו זמין.")
    params = inspect.signature(serve).parameters
    accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    for name, value in (("host", args.host), ("port", args.port),
                        ("token", token),
                        ("allowed_hosts", args.allowed_hosts)):
        if accepts_kwargs or name in params:
            kwargs[name] = value
    print(f"StockDesk Pro פועל על http://{args.host}:{args.port} (Ctrl+C לעצירה)",
          file=sys.stderr)
    result = serve(db, **kwargs)
    # If serve returned a server instead of blocking — run it here.
    serve_forever = getattr(result, "serve_forever", None)
    if callable(serve_forever):
        try:
            serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            close = getattr(result, "server_close", None)
            if callable(close):
                close()
    return 0


def _dispatch(db: str, args: argparse.Namespace) -> int:
    command = args.command

    if command == "serve":
        return _run_serve(db, args)

    from . import io_csv, reports, services

    store = _open_store(db)
    try:
        if command == "init":
            _print_json({"ok": True, "db": db, "version": __version__})
            return 0

        if command == "seed-demo":
            _print_json(services.seed_demo(store))
            return 0

        if command == "add-supplier":
            data = _parse_json_object(args.json_text, "JSON של ספק")
            _print_json(store.add_supplier(data))
            return 0

        if command == "add-product":
            data = _parse_json_object(args.json_text, "JSON של מוצר")
            _print_json(_with_on_hand(store, store.add_product(data)))
            return 0

        if command == "list":
            if args.kind == "suppliers":
                rows, title = store.list_suppliers(), "ספקים:"
            elif args.kind == "products":
                rows = [_with_on_hand(store, p)
                        for p in store.list_products(active_only=args.active_only)]
                title = "מוצרים:"
            elif args.kind == "pos":
                rows, title = store.list_pos(status=args.status), "הזמנות רכש:"
            else:  # movements
                rows = store.list_movements(product_id=args.product, limit=args.limit)
                title = "תנועות מלאי:"
            if args.as_json:
                _print_json(rows)
            else:
                _print_rows(rows, title)
            return 0

        if command == "show":
            if args.kind == "product":
                _print_json(_with_on_hand(store, store.get_product(args.id)))
            elif args.kind == "supplier":
                _print_json(store.get_supplier(args.id))
            else:
                _print_json(store.get_po(args.id))
            return 0

        if command == "move":
            _print_json(store.add_movement(
                args.product, args.kind, args.qty,
                unit_cost_agorot=args.unit_cost_agorot,
                ref=args.ref, note=args.note))
            return 0

        if command == "sale":
            _print_json(services.record_sale(store, args.product, args.qty, ref=args.ref))
            return 0

        if command == "adjust":
            result = services.adjust_stock(store, args.product, args.to_qty, note=args.note)
            if result is None:
                _print_json({"adjusted": False, "product_id": args.product,
                             "on_hand": store.on_hand(args.product)})
            else:
                _print_json(result)
            return 0

        if command == "create-po":
            data = _parse_json_object(args.json_text, "JSON של הזמנת רכש")
            if "supplier_id" not in data or "items" not in data:
                raise _BadJson('JSON של הזמנת רכש חייב לכלול "supplier_id" ו־"items".')
            if not isinstance(data["items"], list):
                raise _BadJson('"items" חייב להיות רשימה.')
            _print_json(store.create_po(
                data["supplier_id"], data["items"],
                expected_date=data.get("expected_date"),
                note=data.get("note", "") or ""))
            return 0

        if command == "send-po":
            store.set_po_status(args.id, "sent")
            _print_json(store.get_po(args.id))
            return 0

        if command == "cancel-po":
            store.set_po_status(args.id, "cancelled")
            _print_json(store.get_po(args.id))
            return 0

        if command == "receive-po":
            receipts = None
            if args.json_text is not None:
                raw = _parse_json_object(args.json_text, "JSON של קבלת סחורה")
                receipts = {}
                for key, value in raw.items():
                    try:
                        product_id = int(key)
                    except (TypeError, ValueError) as exc:
                        raise _BadJson(
                            f"מזהה מוצר לא תקף ב־JSON של קבלת סחורה: {key!r}") from exc
                    if isinstance(value, bool) or not isinstance(value, int):
                        raise _BadJson(
                            f"כמות שהתקבלה חייבת להיות מספר שלם (מוצר {key}).")
                    receipts[product_id] = value
            _print_json(services.receive_po(store, args.id, receipts))
            return 0

        if command == "low-stock":
            _print_json(services.low_stock(store))
            return 0

        if command == "reorder-plan":
            _print_json(services.reorder_plan(store))
            return 0

        if command == "valuation":
            _print_json(services.valuation(store))
            return 0

        if command == "dead-stock":
            _print_json(services.dead_stock(store, days=args.days))
            return 0

        if command == "dashboard":
            return _write_out(reports.dashboard_md(store), args.out, db=db)

        if command == "po-doc":
            return _write_out(reports.purchase_order_md(store, args.id), args.out, db=db)

        if command == "export":
            exporter = {
                "products": io_csv.export_products_csv,
                "suppliers": io_csv.export_suppliers_csv,
                "movements": io_csv.export_movements_csv,
            }[args.kind]
            return _write_out(exporter(store), args.out, db=db)

        if command == "import":
            text = Path(args.file).expanduser().read_text(encoding="utf-8-sig")
            importer = (io_csv.import_products_csv if args.kind == "products"
                        else io_csv.import_suppliers_csv)
            _print_json(importer(store, text))
            return 0

        raise _BadJson(f"פקודה לא מוכרת: {command}")
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns exit code (0 success, 1 domain error, 2 invalid input)."""
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        db, rest = _extract_db(raw)
    except _BadJson as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 2

    parser = _build_parser()
    args = parser.parse_args(rest)  # argparse errors -> exit code 2, --help -> 0
    if not args.command:
        parser.print_help(sys.stderr)
        return 2

    try:
        return _dispatch(db, args)
    except _BadJson as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 2
    except StockDeskError as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        # For example, --db pointing to a directory or a corrupted/locked file.
        print(f"שגיאה: בעיה במסד הנתונים '{db}': {exc}", file=sys.stderr)
        return 1
    except OverflowError as exc:
        print(f"שגיאה: מספר גדול מדי: {exc}", file=sys.stderr)
        return 1
    except UnicodeDecodeError:
        print("שגיאה: הקובץ אינו טקסט UTF-8 תקין.", file=sys.stderr)
        return 1
    except ValueError as exc:
        # For example: server on a non-loopback host without a token.
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("הופסק על ידי המשתמש.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
