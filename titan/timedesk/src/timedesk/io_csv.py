"""CSV export/import for clients, projects, and time entries.

Exports are plain UTF-8 CSV with a header row (openable in Excel /
Google Sheets). Imports validate the header, then apply rows one by
one through the service layer so every domain rule still holds; a bad
row aborts the import with its line number. Entry import resolves the
client and project by name, creating them when missing (the project
rate comes from the row's ``hourly_rate`` when creating), and entries
whose exact (project, started_at, ended_at, description) already
exists are skipped, so re-importing the same file is safe.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal

from .domain import parse_datetime
from .errors import ValidationError
from .services import TimeDeskService

__all__ = ["KINDS", "export_csv", "import_csv"]

KINDS = ("clients", "projects", "entries")

_HEADERS = {
    "clients": ["id", "name", "email", "notes", "archived"],
    "projects": ["id", "client_name", "name", "hourly_rate",
                 "rounding_minutes", "archived"],
    "entries": ["id", "client_name", "project_name", "description",
                "started_at", "ended_at", "entry_date", "raw_seconds",
                "billable_seconds", "hourly_rate", "amount", "billable",
                "billed", "source", "rounding_minutes"],
}


def _rounding_for(service, project_id):
    try:
        return service.store.get_project(project_id)["rounding_minutes"]
    except Exception:
        return 0


def _bool_text(value: bool) -> str:
    return "1" if value else "0"


def _parse_bool(value, field: str) -> bool:
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y"):
        return True
    if text in ("0", "false", "no", "n", ""):
        return False
    raise ValidationError(f"{field} must be 0 or 1, got {value!r}")


def export_csv(service: TimeDeskService, kind: str) -> str:
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {', '.join(KINDS)}")
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_HEADERS[kind],
                            lineterminator="\n")
    writer.writeheader()
    if kind == "clients":
        for c in service.list_clients(include_archived=True):
            writer.writerow({
                "id": c["id"], "name": c["name"], "email": c["email"] or "",
                "notes": c["notes"], "archived": _bool_text(c["archived"]),
            })
    elif kind == "projects":
        for p in service.list_projects(include_archived=True):
            writer.writerow({
                "id": p["id"], "client_name": p["client_name"],
                "name": p["name"], "hourly_rate": str(p["hourly_rate"]),
                "rounding_minutes": p["rounding_minutes"],
                "archived": _bool_text(p["archived"]),
            })
    else:
        for e in service.store.list_entries():
            writer.writerow({
                "id": e["id"], "client_name": e["client_name"],
                "project_name": e["project_name"],
                "description": e["description"],
                "started_at": e["started_at"], "ended_at": e["ended_at"],
                "entry_date": e["entry_date"],
                "raw_seconds": e["raw_seconds"],
                "billable_seconds": e["billable_seconds"],
                "hourly_rate": str(e["hourly_rate"]),
                "amount": str(e["amount"]),
                "billable": _bool_text(e["billable"]),
                "billed": _bool_text(e["billed"]),
                "source": e["source"],
                "rounding_minutes": _rounding_for(service, e["project_id"]),
            })
    return buffer.getvalue()


def _read_rows(kind: str, text: str) -> list[dict]:
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV input is empty")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if reader.fieldnames is None:
        raise ValidationError("CSV input has no header row")
    headers = [h.strip() for h in reader.fieldnames]
    required = {
        "clients": {"name"},
        "projects": {"client_name", "name", "hourly_rate"},
        "entries": {"client_name", "project_name", "started_at", "ended_at"},
    }[kind]
    missing = required - set(headers)
    if missing:
        raise ValidationError(
            f"CSV is missing required column(s): {', '.join(sorted(missing))}"
        )
    rows = []
    for line_no, row in enumerate(reader, start=2):
        if row is None or all(
            v is None or str(v).strip() == "" for v in row.values()
        ):
            continue
        rows.append((line_no, {k.strip(): (v or "") for k, v in row.items()
                               if k is not None}))
    return rows


def import_csv(service: TimeDeskService, kind: str, text: str) -> dict:
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {', '.join(KINDS)}")
    rows = _read_rows(kind, text)
    created = skipped = 0
    for line_no, row in rows:
        try:
            if kind == "clients":
                if service.store.find_client_by_name(row["name"].strip()):
                    skipped += 1
                    continue
                service.add_client(row["name"], row.get("email") or None,
                                   row.get("notes", ""))
                created += 1
            elif kind == "projects":
                client = service.store.find_client_by_name(
                    row["client_name"].strip()
                )
                if client is None:
                    client = service.add_client(row["client_name"])
                if service.store.find_project_by_name(
                        client["id"], row["name"].strip()):
                    skipped += 1
                    continue
                service.add_project(
                    client["id"], row["name"], row["hourly_rate"],
                    row.get("rounding_minutes") or 0,
                )
                created += 1
            else:
                client = service.store.find_client_by_name(
                    row["client_name"].strip()
                )
                if client is None:
                    client = service.add_client(row["client_name"])
                project = service.store.find_project_by_name(
                    client["id"], row["project_name"].strip()
                )
                if project is None:
                    rate = (row.get("hourly_rate") or "").strip()
                    if not rate:
                        raise ValidationError(
                            "hourly_rate is required to create project "
                            f"{row['project_name']!r}"
                        )
                    project = service.add_project(
                        client["id"], row["project_name"], rate,
                        row.get("rounding_minutes") or 0,
                    )
                started = parse_datetime(row["started_at"])
                ended = parse_datetime(row["ended_at"])
                description = row.get("description", "")
                duplicate = any(
                    e["started_at"] == started.isoformat()
                    and e["ended_at"] == ended.isoformat()
                    and e["description"] == description.strip()
                    for e in service.store.list_entries(
                        project_id=project["id"])
                )
                if duplicate:
                    skipped += 1
                    continue
                service.add_entry(
                    project["id"], description=description,
                    started_at=started, ended_at=ended,
                    billable=_parse_bool(row.get("billable", "1"), "billable"),
                    billed=_parse_bool(row.get("billed", "0"), "billed"),
                    hourly_rate=(row.get("hourly_rate") or "").strip() or None,
                    _max_seconds=7 * 24 * 3600,
                )
                created += 1
        except ValidationError as exc:
            raise ValidationError(f"line {line_no}: {exc}") from None
    return {"kind": kind, "created": created, "skipped": skipped}
