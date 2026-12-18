"""Command-line interface for lead-desk.

Stdlib only. The domain logic lives in ``core``, ``messages`` and
``report``; this module only parses arguments, persists leads as JSON,
and prints results in a stable, script-friendly format.
"""

from __future__ import annotations

import argparse
import dataclasses
import inspect
import json
import os
import sys
import tempfile
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path

from .core import STATUSES, Lead, due_leads, score_lead, validate_lead
from .messages import followup_message
from .report import format_summary, summarize

__all__ = ["load_leads", "save_leads", "main"]

DEFAULT_DB = "leads.json"

# Fallbacks used only if ``Lead`` requires a field that the user did not
# supply on the command line (i.e. the dataclass defines no default).
_FIELD_FALLBACKS = {
    "business_type": "",
    "source": "",
    "interest": 0,
    "last_contact": None,
    "followups_sent": 0,
    "notes": "",
}


def _build_lead(values: Mapping) -> Lead:
    """Construct a ``Lead`` from ``values``, omitting ``None`` entries.

    Omitting unset values lets ``Lead``'s own defaults apply. If ``Lead``
    has no default for a required field, a neutral fallback is supplied
    so that e.g. ``add --name X`` still works.
    """
    provided = {key: value for key, value in values.items() if value is not None}
    try:
        return Lead(**provided)
    except TypeError:
        from_dict = getattr(Lead, "from_dict", None)
        if callable(from_dict):
            return from_dict(dict(provided))
        filled = dict(provided)
        try:
            parameters = inspect.signature(Lead).parameters
        except (TypeError, ValueError):
            raise
        for name, param in parameters.items():
            if name in filled or param.default is not inspect.Parameter.empty:
                continue
            if param.kind in (inspect.Parameter.VAR_POSITIONAL,
                              inspect.Parameter.VAR_KEYWORD):
                continue
            if name == "status" and STATUSES:
                filled[name] = next(iter(STATUSES))
            elif name in _FIELD_FALLBACKS:
                filled[name] = _FIELD_FALLBACKS[name]
        return Lead(**filled)


def load_leads(path) -> list[Lead]:
    """Load leads from a JSON file holding a list of dicts.

    A missing (or empty) file means "no leads yet" and returns ``[]``.
    """
    db_path = Path(path)
    if not db_path.exists():
        return []
    text = db_path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError(f"{db_path}: expected a JSON list of leads")
    leads = []
    for item in data:
        if not isinstance(item, Mapping):
            raise ValueError(f"{db_path}: each lead must be a JSON object")
        leads.append(_build_lead(item))
    return leads


def _lead_to_dict(lead: Lead) -> dict:
    if dataclasses.is_dataclass(lead) and not isinstance(lead, type):
        return dataclasses.asdict(lead)
    to_dict = getattr(lead, "to_dict", None)
    if callable(to_dict):
        return dict(to_dict())
    if isinstance(lead, Mapping):
        return dict(lead)
    return dict(vars(lead))


def _json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def save_leads(path, leads) -> None:
    """Persist ``leads`` as JSON, atomically (temp file + replace)."""
    db_path = Path(path)
    parent = db_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    payload = [_lead_to_dict(lead) for lead in leads]

    fd, tmp_name = tempfile.mkstemp(
        dir=str(parent), prefix=db_path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                payload,
                handle,
                ensure_ascii=False,
                indent=2,
                default=_json_default,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, db_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _validation_errors(lead: Lead) -> list[str]:
    """Normalize ``validate_lead`` outcomes to a list of error strings.

    Accepts the plausible contract shapes: raising ``ValueError``,
    returning a list/tuple/set of errors, an error string, ``False``,
    or ``None``/``True``/empty for success.
    """
    try:
        result = validate_lead(lead)
    except ValueError as exc:
        return [str(exc) or "invalid lead"]
    if result is None or result is True:
        return []
    if result is False:
        return ["invalid lead"]
    if isinstance(result, str):
        return [result] if result.strip() else []
    if isinstance(result, (list, tuple, set)):
        return [str(error) for error in result if str(error).strip()]
    return []


def _call_with_today(func, *args):
    """Call ``func(*args)``, appending today's date if it accepts one.

    ``score_lead``/``due_leads`` take ``(..., today)`` in the current
    core contract; tolerating the one-argument shape keeps the CLI
    working if that contract is ever simplified.
    """
    try:
        parameters = [
            param
            for param in inspect.signature(func).parameters.values()
            if param.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
        ]
    except (TypeError, ValueError):
        parameters = []
    accepts_today = len(parameters) > len(args) or any(
        param.kind is inspect.Parameter.VAR_POSITIONAL for param in parameters
    )
    if accepts_today:
        return func(*args, date.today())
    return func(*args)


def _due(leads: list[Lead]) -> list[Lead]:
    return list(_call_with_today(due_leads, leads))


def _format_lead(lead: Lead) -> str:
    return f"{lead.name} | {lead.status} | {_call_with_today(score_lead, lead)}"


def _add_db_argument(parser: argparse.ArgumentParser, *, top_level: bool) -> None:
    if top_level:
        parser.add_argument(
            "--db",
            default=DEFAULT_DB,
            help=f"path to the leads JSON file (default: {DEFAULT_DB})",
        )
    else:
        # Also accept --db after the subcommand, without letting its
        # absence overwrite the top-level value.
        parser.add_argument(
            "--db",
            default=argparse.SUPPRESS,
            help="path to the leads JSON file",
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lead-desk", description="Track and follow up on leads."
    )
    _add_db_argument(parser, top_level=True)
    subparsers = parser.add_subparsers(dest="command", required=True)

    add = subparsers.add_parser("add", help="add a new lead")
    _add_db_argument(add, top_level=False)
    add.add_argument("--name", required=True, help="lead name")
    add.add_argument("--business-type", help="type of business")
    add.add_argument("--source", help="where the lead came from")
    add.add_argument("--status", choices=STATUSES, help="lead status")
    add.add_argument("--interest", type=int, help="interest level (integer)")
    add.add_argument("--last-contact", help="last contact date (YYYY-MM-DD)")
    add.add_argument(
        "--followups-sent", type=int, help="number of follow-ups already sent"
    )
    add.add_argument("--notes", help="free-text notes")

    listing = subparsers.add_parser("list", help="list all leads")
    _add_db_argument(listing, top_level=False)

    due = subparsers.add_parser("due", help="list leads due for follow-up")
    _add_db_argument(due, top_level=False)

    message = subparsers.add_parser(
        "message", help="print a follow-up message for a lead"
    )
    _add_db_argument(message, top_level=False)
    message.add_argument("--name", required=True, help="lead name")

    stats = subparsers.add_parser("stats", help="print summary statistics")
    _add_db_argument(stats, top_level=False)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    db_path = getattr(args, "db", DEFAULT_DB)

    try:
        leads = load_leads(db_path)
    except (OSError, ValueError) as exc:
        print(f"error: cannot load {db_path}: {exc}", file=sys.stderr)
        return 2

    if args.command == "add":
        lead = _build_lead(
            {
                "name": args.name,
                "business_type": args.business_type,
                "source": args.source,
                "status": args.status,
                "interest": args.interest,
                "last_contact": args.last_contact,
                "followups_sent": args.followups_sent,
                "notes": args.notes,
            }
        )
        errors = _validation_errors(lead)
        if errors:
            for error in errors:
                print(f"error: {error}", file=sys.stderr)
            return 2
        leads.append(lead)
        try:
            save_leads(db_path, leads)
        except OSError as exc:
            print(f"error: cannot save {db_path}: {exc}", file=sys.stderr)
            return 2
        print(_format_lead(lead))
        return 0

    if args.command == "list":
        for lead in leads:
            print(_format_lead(lead))
        return 0

    if args.command == "due":
        for lead in _due(leads):
            print(_format_lead(lead))
        return 0

    if args.command == "message":
        for lead in leads:
            if lead.name == args.name:
                try:
                    print(followup_message(lead))
                except ValueError as exc:
                    # e.g. a closed lead (won/lost/do_not_contact)
                    print(f"error: {exc}", file=sys.stderr)
                    return 2
                return 0
        print(f"error: lead not found: {args.name}", file=sys.stderr)
        return 2

    if args.command == "stats":
        print(format_summary(summarize(leads, date.today())))
        return 0

    return 2  # pragma: no cover - argparse enforces a known subcommand


if __name__ == "__main__":
    raise SystemExit(main())
