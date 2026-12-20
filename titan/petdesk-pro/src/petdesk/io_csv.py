"""CSV import/export for PetDesk Pro.

Exports are plain UTF-8 CSV. String cells that a spreadsheet could
interpret as a formula (leading =, +, -, @) are prefixed with an
apostrophe on export and un-prefixed again on import, so round-trips
preserve the original value. Imports validate every row through the
service layer; a bad row aborts the import with the row number, and
rows already imported in that call stay imported (documented, so the
operator can fix the file and re-import the remainder).

Importable kinds: customers, suppliers, products, pets, services,
staff, vaccinations. Appointments, invoices and batches are
export-only. Import assigns NEW ids; id / customer_id / pet_id /
supplier_id values in the file refer to records already in the target
database, so import in dependency order (customers before pets,
suppliers before products, pets before vaccinations).
"""
from __future__ import annotations

import csv
import io
import re

from .errors import ValidationError

EXPORTS = {
    "customers": ["id", "name", "phone", "email", "address",
                  "discount_percent", "credit_limit_cents",
                  "payment_terms_days", "loyalty_points", "no_show_count",
                  "notes", "active"],
    "pets": ["id", "customer_id", "name", "species", "breed", "sex",
             "birthdate", "weight_grams", "temperament", "allergies",
             "medical_notes", "handling_flags", "microchip", "active"],
    "products": ["id", "name", "sku", "category", "brand", "species",
                 "cost_cents", "price_cents", "default_shelf_life_days",
                 "low_stock_qty", "supplier_id", "notes", "active"],
    "suppliers": ["id", "name", "contact_name", "phone", "email",
                  "lead_time_days", "notes", "active"],
    "services": ["id", "name", "category", "is_addon", "base_minutes",
                 "extra_minutes_per_size", "price_s_cents", "price_m_cents",
                 "price_l_cents", "price_xl_cents", "required_skill",
                 "species", "description", "active"],
    "staff": ["id", "name", "role", "phone", "email", "skills", "active"],
    "appointments": ["id", "customer_id", "pet_id", "groomer_id",
                     "station_id", "starts_at", "ends_at", "status",
                     "gross_cents", "deposit_required_cents",
                     "deposit_paid_cents", "invoice_id"],
    "invoices": ["id", "customer_id", "kind", "status", "issued_on",
                 "due_on", "net_cents", "vat_cents", "gross_cents",
                 "paid_cents"],
    "vaccinations": ["id", "pet_id", "kind", "given_on", "expires_on",
                     "vet_name", "notes"],
    "batches": ["id", "product_id", "qty_received", "qty_remaining",
                "received_on", "expires_on", "unit_cost_cents", "lot_code"],
}

_TABLE_FOR = {"services": "grooming_services"}

# Columns a file must contain to be importable at all; a file without
# them (wrong kind, garbage) errors instead of importing 0 rows.
REQUIRED_COLUMNS = {
    "customers": ("name",),
    "suppliers": ("name",),
    "products": ("name",),
    "pets": ("customer_id", "name"),
    "services": ("name",),
    "staff": ("name",),
    "vaccinations": ("pet_id", "expires_on"),
}

_FORMULA_LEADERS = ("=", "+", "-", "@")


def _sanitize(value):
    """Prefix spreadsheet-formula-looking strings with an apostrophe."""
    if isinstance(value, str) and value.lstrip()[:1] in _FORMULA_LEADERS:
        return "'" + value
    return value


def _unsanitize(value):
    if len(value) > 1 and value[0] == "'" and \
            value[1:].lstrip()[:1] in _FORMULA_LEADERS:
        return value[1:]
    return value


def _write(rows, fields):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({f: _sanitize("" if row.get(f) is None
                                       else row.get(f))
                         for f in fields})
    return buffer.getvalue()


def export_csv(service, kind):
    if kind not in EXPORTS:
        raise ValidationError(
            f"Unknown export kind {kind!r}. Choose: "
            f"{', '.join(sorted(EXPORTS))}")
    table = _TABLE_FOR.get(kind, kind)
    rows = service.store.query(f"SELECT * FROM {table} ORDER BY id")
    if kind == "staff":
        for row in rows:
            # Semicolon-joined so the cell needs no CSV quoting and
            # re-imports cleanly.
            row["skills"] = ";".join(
                s for s in (row["skills"] or "").split(",") if s)
    return _write(rows, EXPORTS[kind])


def _read(kind, text):
    if kind not in REQUIRED_COLUMNS:
        raise ValidationError(
            f"Import is not supported for {kind!r}. Supported: "
            f"{', '.join(sorted(REQUIRED_COLUMNS))}.")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV content is empty.")
    # Tolerate a UTF-8 BOM (Excel) and padded header names.
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError("CSV has no header row.")
    headers = [(h or "").strip().lstrip("\ufeff").strip()
               for h in reader.fieldnames]
    missing = [c for c in REQUIRED_COLUMNS[kind] if c not in headers]
    if missing:
        raise ValidationError(
            f"CSV for {kind} is missing required column(s): "
            f"{', '.join(missing)}. Header found: "
            f"{', '.join(h for h in headers if h) or '(none)'}.")
    rows = []
    for raw in reader:
        if None in raw and raw[None]:
            raise ValidationError(
                "CSV row has more fields than the header.")
        row = {(k or "").strip().lstrip("\ufeff").strip(): v
               for k, v in raw.items() if k is not None}
        if all(not (v or "").strip() for v in row.values()):
            continue  # blank line
        rows.append(row)
    return rows


def _int(row, field, default=0):
    value = (row.get(field) or "").strip()
    if value == "":
        return default
    try:
        return int(value)
    except ValueError:
        raise ValidationError(f"{field} must be an integer, got {value!r}.")


def _bool(row, field, default=False):
    value = (row.get(field) or "").strip().lower()
    if value == "":
        return default
    if value in ("1", "true", "yes"):
        return True
    if value in ("0", "false", "no"):
        return False
    raise ValidationError(f"{field} must be true/false, got {value!r}.")


def import_csv(service, kind, text):
    rows = _read(kind, text)
    imported = []
    for index, row in enumerate(rows, start=2):  # header is row 1
        try:
            imported.append(_import_row(service, kind, row))
        except Exception as exc:
            raise ValidationError(
                f"CSV row {index}: {exc} "
                f"({len(imported)} row(s) imported before the error). "
            ) from None
    return {"kind": kind, "imported": len(imported), "ids": imported}


def _maybe_deactivate(service, kind, row, record_id):
    if "active" in row and not _bool(row, "active", default=True):
        updater = {"customers": service.update_customer,
                   "suppliers": service.update_supplier,
                   "products": service.update_product,
                   "pets": service.update_pet,
                   "services": service.update_service,
                   "staff": service.update_staff}[kind]
        updater(record_id, active=False)


def _import_row(service, kind, row):
    get = lambda f: _unsanitize((row.get(f) or "").strip())  # noqa: E731
    if kind == "customers":
        loyalty = _int(row, "loyalty_points")
        if loyalty < 0:
            raise ValidationError("loyalty_points must not be negative.")
        no_shows = _int(row, "no_show_count")
        if no_shows < 0:
            raise ValidationError("no_show_count must not be negative.")
        customer = service.add_customer(
            get("name"), phone=get("phone"), email=get("email"),
            address=get("address"),
            discount_percent=_int(row, "discount_percent"),
            credit_limit_cents=_int(row, "credit_limit_cents"),
            payment_terms_days=_int(row, "payment_terms_days"),
            notes=get("notes"))
        if loyalty:
            service.adjust_loyalty(customer["id"], loyalty,
                                   reason="csv import")
        if no_shows:
            service.store.execute(
                "UPDATE customers SET no_show_count=? WHERE id=?",
                (no_shows, customer["id"]))
        _maybe_deactivate(service, kind, row, customer["id"])
        return customer["id"]
    if kind == "suppliers":
        supplier = service.add_supplier(
            get("name"), contact_name=get("contact_name"),
            phone=get("phone"), email=get("email"),
            lead_time_days=_int(row, "lead_time_days", 2),
            notes=get("notes"))
        _maybe_deactivate(service, kind, row, supplier["id"])
        return supplier["id"]
    if kind == "products":
        supplier_id = _int(row, "supplier_id", 0) or None
        product = service.add_product(
            get("name"), sku=get("sku"),
            category=get("category") or "other", brand=get("brand"),
            species=get("species") or "other",
            cost_cents=_int(row, "cost_cents"),
            price_cents=_int(row, "price_cents"),
            default_shelf_life_days=_int(row, "default_shelf_life_days",
                                         365),
            low_stock_qty=_int(row, "low_stock_qty"),
            supplier_id=supplier_id, notes=get("notes"))
        _maybe_deactivate(service, kind, row, product["id"])
        return product["id"]
    if kind == "pets":
        pet = service.add_pet(
            _int(row, "customer_id"), get("name"),
            species=get("species") or "dog", breed=get("breed"),
            sex=get("sex"), birthdate=get("birthdate") or None,
            weight_grams=_int(row, "weight_grams", 5000),
            temperament=get("temperament") or "unknown",
            allergies=get("allergies"),
            medical_notes=get("medical_notes"),
            handling_flags=get("handling_flags"),
            microchip=get("microchip"))
        _maybe_deactivate(service, kind, row, pet["id"])
        return pet["id"]
    if kind == "services":
        svc = service.add_service(
            get("name"), category=get("category") or "other",
            is_addon=_bool(row, "is_addon"),
            base_minutes=_int(row, "base_minutes", 60),
            extra_minutes_per_size=_int(row, "extra_minutes_per_size", 15),
            price_s_cents=_int(row, "price_s_cents"),
            price_m_cents=_int(row, "price_m_cents", -1)
            if get("price_m_cents") else None,
            price_l_cents=_int(row, "price_l_cents", -1)
            if get("price_l_cents") else None,
            price_xl_cents=_int(row, "price_xl_cents", -1)
            if get("price_xl_cents") else None,
            required_skill=get("required_skill"),
            species=get("species"), description=get("description"))
        _maybe_deactivate(service, kind, row, svc["id"])
        return svc["id"]
    if kind == "staff":
        # Accept both separators: exports use ';', hand-written files
        # often use ',' (quoted) -- splitting on only one of them
        # broke the export->import round-trip.
        skills = [s.strip() for s in re.split(r"[;,]", get("skills"))
                  if s.strip()]
        member = service.add_staff(
            get("name"), role=get("role") or "groomer",
            phone=get("phone"), email=get("email"), skills=skills)
        _maybe_deactivate(service, kind, row, member["id"])
        return member["id"]
    if kind == "vaccinations":
        return service.add_vaccination(
            _int(row, "pet_id"), get("kind") or "rabies",
            expires_on=get("expires_on") or None,
            given_on=get("given_on") or None,
            vet_name=get("vet_name"), notes=get("notes"))["id"]
    raise ValidationError(
        f"Import is not supported for {kind!r}. Supported: "
        f"{', '.join(sorted(REQUIRED_COLUMNS))}.")
