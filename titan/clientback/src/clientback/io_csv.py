"""CSV export/import: clients.csv, visits.csv, messages.csv in a folder."""

from __future__ import annotations

import csv
import sqlite3
from datetime import date
from pathlib import Path

from . import domain
from .errors import ValidationError
from .store import Store

CLIENT_FIELDS = ["id", "name", "phone", "birthday"]
VISIT_FIELDS = ["id", "client_id", "day", "treatment", "amount"]
MESSAGE_FIELDS = ["id", "client_id", "kind", "sent_day", "text"]


def export_csv(store: Store, directory: str | Path) -> dict:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    counts = {}
    with open(directory / "clients.csv", "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=CLIENT_FIELDS)
        writer.writeheader()
        rows = store.list_clients()
        for c in rows:
            writer.writerow({"id": c.id, "name": c.name, "phone": c.phone,
                             "birthday": c.birthday.isoformat() if c.birthday else ""})
        counts["clients"] = len(rows)
    with open(directory / "visits.csv", "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=VISIT_FIELDS)
        writer.writeheader()
        rows = store.list_visits()
        for v in rows:
            writer.writerow({"id": v.id, "client_id": v.client_id,
                             "day": v.day.isoformat(), "treatment": v.treatment,
                             "amount": domain.format_money(v.amount_cents).replace(",", "")})
        counts["visits"] = len(rows)
    with open(directory / "messages.csv", "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=MESSAGE_FIELDS)
        writer.writeheader()
        rows = store.list_messages()
        for m in rows:
            writer.writerow({"id": m.id, "client_id": m.client_id, "kind": m.kind,
                             "sent_day": m.sent_day.isoformat(), "text": m.text})
        counts["messages"] = len(rows)
    return counts


def _read_rows(path: Path, required: list[str]) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise ValidationError(f"{path.name}: missing header row")
        missing = [f for f in required if f not in reader.fieldnames]
        if missing:
            raise ValidationError(f"{path.name}: missing columns {missing}")
        return list(reader)


def _optional_id(row: dict, field: str = "id"):
    raw = (row.get(field) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ValidationError(f"{field} must be an integer, got {raw!r}") from None
    if value <= 0:
        raise ValidationError(f"{field} must be positive")
    return value


def import_csv(store: Store, directory: str | Path,
               today: date | None = None) -> dict:
    """Import CSV files. IDs are preserved when present.

    The whole import is validated row by row; a bad row aborts with a
    clear error naming the file and line. Rows already imported before
    the bad row stay imported, so fix the file and re-import the rest
    into a fresh database, or import into an empty database to be safe.
    """
    today = today or date.today()
    directory = Path(directory)
    if not directory.is_dir():
        raise ValidationError(f"import directory not found: {directory}")
    counts = {"clients": 0, "visits": 0, "messages": 0}
    try:
        for i, row in enumerate(_read_rows(directory / "clients.csv",
                                           ["name"]), start=2):
            try:
                birthday_raw = (row.get("birthday") or "").strip()
                birthday = domain.parse_date(birthday_raw, "birthday") if birthday_raw else None
                store.add_client(domain.validate_name(row.get("name", "")),
                                 domain.validate_phone(row.get("phone", "")),
                                 domain.validate_birthday(birthday, today),
                                 client_id=_optional_id(row))
            except ValidationError as exc:
                raise ValidationError(f"clients.csv line {i}: {exc}") from None
            counts["clients"] += 1
        for i, row in enumerate(_read_rows(directory / "visits.csv",
                                           ["client_id", "day", "treatment", "amount"]),
                                start=2):
            try:
                client_id = _optional_id(row, "client_id")
                if client_id is None:
                    raise ValidationError("client_id is required")
                store.add_visit(client_id,
                                domain.validate_visit_day(
                                    domain.parse_date(row.get("day", ""), "day"), today),
                                domain.validate_treatment(row.get("treatment", "")),
                                domain.parse_amount_cents(row.get("amount", "")),
                                visit_id=_optional_id(row))
            except ValidationError as exc:
                raise ValidationError(f"visits.csv line {i}: {exc}") from None
            counts["visits"] += 1
        for i, row in enumerate(_read_rows(directory / "messages.csv",
                                           ["client_id", "kind", "sent_day"]), start=2):
            try:
                client_id = _optional_id(row, "client_id")
                if client_id is None:
                    raise ValidationError("client_id is required")
                store.add_message(client_id, domain.validate_kind(row.get("kind", "")),
                                  domain.parse_date(row.get("sent_day", ""), "sent_day"),
                                  row.get("text", "") or "",
                                  message_id=_optional_id(row))
            except ValidationError as exc:
                raise ValidationError(f"messages.csv line {i}: {exc}") from None
            counts["messages"] += 1
    except sqlite3.IntegrityError as exc:
        raise ValidationError(f"import conflict (duplicate id or unknown client): {exc}") from None
    return counts
