#!/usr/bin/env python3
"""CSV Schema Contract Gate.

Offline, deterministic validation of CSV files against an explicit
schema contract, plus privacy-safe profiling, schema-diff breaking
change detection, and schema fingerprinting.

Values from the CSV are never printed in full: errors carry a masked
preview (first character + length) so reports are safe to paste into
tickets and CI logs.

Exit codes (the contract callers must honour):
    0  PASS / compatible
    2  PASS_WITH_WARNINGS
    3  FAIL / breaking change -- do not load / do not ship
    1  ERROR -- the gate itself failed; fail closed, load nothing
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sys
import uuid
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse

EXIT_PASS = 0
EXIT_ERROR = 1
EXIT_WARN = 2
EXIT_FAIL = 3

TYPES = {"string", "int", "float", "decimal", "bool", "date",
         "datetime", "email", "url", "uuid"}
# Type widenings that do not break existing consumers.
WIDENING = {("int", "float"), ("int", "decimal"), ("float", "decimal"),
            ("int", "string"), ("float", "string"), ("decimal", "string"),
            ("bool", "string"), ("date", "string"), ("datetime", "string"),
            ("email", "string"), ("url", "string"), ("uuid", "string")}

TOP_KEYS = {"name", "version", "columns", "allow_extra_columns",
            "min_rows", "max_rows", "composite_unique", "null_tokens"}
COLUMN_KEYS = {"name", "type", "required", "nullable", "unique",
               "unique_case_insensitive", "enum", "min", "max",
               "min_length", "max_length", "pattern"}


class GateError(Exception):
    """The gate itself cannot decide; callers must fail closed."""


def mask(value: str) -> str:
    """Privacy-safe preview: never the full value."""
    if value == "":
        return "<empty>"
    if len(value) <= 2:
        return f"***({len(value)} chars)"
    return f"{value[0]}***({len(value)} chars)"


def _unique_key(value, type_name: str, case_insensitive: bool) -> str:
    """Normalized identity of a parsed value: 01 == 1, 1.0 == 1.00,
    true == yes == 1 (bool), UUID casing ignored."""
    if isinstance(value, bool):
        key = "true" if value else "false"
    elif isinstance(value, (Decimal, float)):
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
        if dec == 0:
            key = "0"
        else:
            sign, digits, exponent = dec.as_tuple()
            digits = list(digits)
            while digits and digits[-1] == 0:
                digits.pop()
                exponent += 1
            key = f"{'-' if sign else ''}{''.join(map(str, digits))}e{exponent}"
    elif isinstance(value, datetime):
        if value.tzinfo is not None:
            from datetime import timezone
            value = value.astimezone(timezone.utc)
        key = value.isoformat()
    elif isinstance(value, date):
        key = value.isoformat()
    else:
        key = str(value).strip()
        if type_name == "uuid":
            key = key.lower()
    return key.lower() if case_insensitive else key


# --------------------------------------------------------------------------
# Schema loading / strict validation
# --------------------------------------------------------------------------

def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_schema(schema: object) -> dict:
    if not isinstance(schema, dict):
        raise GateError("schema must be a JSON object")
    unknown = set(schema) - TOP_KEYS
    if unknown:
        raise GateError(f"unknown schema keys (typo?): {sorted(unknown)}")
    columns = schema.get("columns")
    if not isinstance(columns, list) or not columns:
        raise GateError("schema.columns must be a non-empty list")
    seen: set[str] = set()
    for col in columns:
        if not isinstance(col, dict):
            raise GateError("each schema column must be an object")
        unknown = set(col) - COLUMN_KEYS
        if unknown:
            raise GateError(f"unknown column keys (typo?): {sorted(unknown)}")
        name = col.get("name")
        if not isinstance(name, str) or not name.strip():
            raise GateError("each column needs a non-empty string name")
        if name in seen:
            raise GateError(f"duplicate column name in schema: {name}")
        seen.add(name)
        if col.get("type", "string") not in TYPES:
            raise GateError(f"column {name}: type must be one of {sorted(TYPES)}")
        for key in ("required", "nullable", "unique", "unique_case_insensitive"):
            if key in col and not isinstance(col[key], bool):
                raise GateError(f"column {name}: {key} must be true or false")
        if col.get("unique_case_insensitive") and not col.get("unique"):
            raise GateError(f"column {name}: unique_case_insensitive without "
                            "unique would silently do nothing")
        if "enum" in col:
            if not isinstance(col["enum"], list) or not col["enum"] or \
                    not all(isinstance(v, str) for v in col["enum"]):
                raise GateError(f"column {name}: enum must be a non-empty list of strings")
            if len(set(col["enum"])) != len(col["enum"]):
                raise GateError(f"column {name}: enum contains duplicates")
            normalized = []
            for v in col["enum"]:
                try:
                    normalized.append(_unique_key(parse_value(v, col.get("type", "string")),
                                                  col.get("type", "string"), False))
                except ValueError as exc:
                    raise GateError(f"column {name}: enum value {mask(v)} is not a "
                                    f"valid {col.get('type', 'string')}: {exc}") from exc
            if len(set(normalized)) != len(normalized):
                raise GateError(f"column {name}: enum values duplicate after "
                                "type normalization (e.g. '01' and '1')")
        for key in ("min", "max"):
            if key in col and (isinstance(col[key], bool)
                               or not isinstance(col[key], (int, float))
                               or (isinstance(col[key], float)
                                   and not math.isfinite(col[key]))):
                raise GateError(f"column {name}: {key} must be a finite number")
        if "min" in col and "max" in col and col["min"] > col["max"]:
            raise GateError(f"column {name}: min is greater than max")
        if ("min" in col or "max" in col) and col.get("type", "string") not in (
                "int", "float", "decimal"):
            raise GateError(f"column {name}: min/max only apply to numeric types")
        for key in ("min_length", "max_length"):
            if key in col and (not _is_int(col[key]) or col[key] < 0):
                raise GateError(f"column {name}: {key} must be a non-negative integer")
        if "min_length" in col and "max_length" in col and \
                col["min_length"] > col["max_length"]:
            raise GateError(f"column {name}: min_length is greater than max_length")
        if "pattern" in col:
            if not isinstance(col["pattern"], str):
                raise GateError(f"column {name}: pattern must be a string")
            try:
                re.compile(col["pattern"])
            except re.error as exc:
                raise GateError(f"column {name}: pattern does not compile: {exc}") from exc
    if "allow_extra_columns" in schema and not isinstance(schema["allow_extra_columns"], bool):
        raise GateError("allow_extra_columns must be true or false")
    for key in ("min_rows", "max_rows"):
        if key in schema and (not _is_int(schema[key]) or schema[key] < 0):
            raise GateError(f"{key} must be a non-negative integer")
    if "min_rows" in schema and "max_rows" in schema and \
            schema["min_rows"] > schema["max_rows"]:
        raise GateError("min_rows is greater than max_rows")
    if "null_tokens" in schema:
        if not isinstance(schema["null_tokens"], list) or \
                not all(isinstance(t, str) for t in schema["null_tokens"]):
            raise GateError("null_tokens must be a list of strings")
    if "composite_unique" in schema:
        cu = schema["composite_unique"]
        if not isinstance(cu, list) or not cu:
            raise GateError("composite_unique must be a non-empty list of column lists")
        for group in cu:
            if not isinstance(group, list) or len(group) < 2 or \
                    not all(isinstance(c, str) for c in group):
                raise GateError("each composite_unique group needs at least 2 column names")
            missing = [c for c in group if c not in seen]
            if missing:
                raise GateError(f"composite_unique references unknown columns: {missing}")
            if len(set(group)) != len(group):
                raise GateError("composite_unique group contains a duplicate column")
        normalized_groups = [tuple(sorted(g)) for g in cu]
        if len(set(normalized_groups)) != len(normalized_groups):
            raise GateError("composite_unique contains a duplicate group")
    for key in ("name", "version"):
        if key in schema and not isinstance(schema[key], str):
            raise GateError(f"schema.{key} must be a string")
    return schema


def load_schema(path: str) -> dict:
    p = Path(path)
    if not p.is_file():
        raise GateError(f"schema file not found: {path} (fail closed)")
    def _no_dupes(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise GateError(f"duplicate key in schema JSON: {k!r} (fail closed)")
            obj[k] = v
        return obj
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"),
                          object_pairs_hook=_no_dupes)
    except GateError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise GateError(f"schema file is not valid JSON: {path}: {exc}") from exc
    return validate_schema(data)


def _canonical(obj):
    if isinstance(obj, dict):
        return {k: _canonical(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_canonical(v) for v in obj]
    if isinstance(obj, float) and obj.is_integer():
        return int(obj)
    return obj


def fingerprint(schema: dict) -> str:
    """Canonical SHA-256: key order, explicit-vs-omitted defaults, enum
    order, and 1 vs 1.0 do not change the fingerprint; any semantic
    change does."""
    canon = _canonical(json.loads(json.dumps(schema)))
    canon.setdefault("allow_extra_columns", False)
    canon.setdefault("min_rows", 0)
    canon.setdefault("null_tokens", [""])
    canon["null_tokens"] = sorted(canon["null_tokens"])
    if "composite_unique" in canon:
        canon["composite_unique"] = sorted(
            sorted(group) for group in canon["composite_unique"])
    for col in canon.get("columns", []):
        col.setdefault("type", "string")
        col.setdefault("required", True)
        col.setdefault("nullable", False)
        col.setdefault("unique", False)
        col.setdefault("unique_case_insensitive", False)
        if "enum" in col:
            try:
                col["enum"] = sorted(
                    _unique_key(parse_value(v, col.get("type", "string")),
                                col.get("type", "string"), False)
                    for v in col["enum"])
            except ValueError:
                col["enum"] = sorted(col["enum"])
    text = json.dumps(canon, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Typed value parsing (strict: no silent coercion)
# --------------------------------------------------------------------------

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?([0-9]+\.[0-9]*|\.[0-9]+|[0-9]+)([eE][+-]?[0-9]+)?$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BOOL = {"true": True, "false": False, "yes": True, "no": False,
         "1": True, "0": False}


def parse_value(raw: str, type_name: str):
    """Return the typed value or raise ValueError. Strict on purpose:
    '1.0' is not an int, 'nan'/'inf' are not floats, '2026-02-30'
    is not a date."""
    v = raw.strip()
    if type_name == "string":
        return raw
    if type_name == "int":
        if not _INT_RE.match(v):
            raise ValueError("not an integer")
        return int(v)
    if type_name == "float":
        if not _FLOAT_RE.match(v):
            raise ValueError("not a number")
        out = float(v)
        if not math.isfinite(out):
            raise ValueError("not a finite number")
        return out
    if type_name == "decimal":
        if not _FLOAT_RE.match(v):
            raise ValueError("not a decimal number")
        try:
            out = Decimal(v)
        except InvalidOperation as exc:
            raise ValueError("not a decimal number") from exc
        if not out.is_finite():
            raise ValueError("not a finite decimal")
        return out
    if type_name == "bool":
        if v.lower() not in _BOOL:
            raise ValueError("not a boolean (true/false/yes/no/1/0)")
        return _BOOL[v.lower()]
    if type_name == "date":
        if not _DATE_RE.match(v):
            raise ValueError("not an ISO date (YYYY-MM-DD)")
        return date.fromisoformat(v)  # raises on 2026-02-30
    if type_name == "datetime":
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
                            r"(:[0-9]{2}(\.[0-9]+)?)?(Z|[+-][0-9]{2}:?[0-9]{2})?", v):
            raise ValueError("not an ISO datetime (YYYY-MM-DDTHH:MM[:SS])")
        offset = re.search(r"([+-])([0-9]{2}):?([0-9]{2})$", v)
        if offset and (int(offset.group(2)) > 23 or int(offset.group(3)) > 59):
            raise ValueError("datetime UTC offset is out of range")
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    if type_name == "email":
        if not _EMAIL_RE.match(v) or ".." in v:
            raise ValueError("not an email address")
        local, _, domain = v.partition("@")
        labels = domain.split(".")
        if not local or local.startswith(".") or local.endswith(".") or \
                any(not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?", lb)
                    for lb in labels):
            raise ValueError("not an email address")
        return v
    if type_name == "url":
        if any(ch.isspace() for ch in v):
            raise ValueError("not an http(s) URL with a host")
        parsed = urlparse(v)
        host = parsed.hostname or ""
        try:
            _ = parsed.port  # raises on a non-numeric/out-of-range port
        except ValueError as exc:
            raise ValueError("URL port is invalid") from exc
        if parsed.port == 0:
            raise ValueError("URL port is invalid")
        if ":" in host:  # IPv6 literal, urlparse already bracket-checked it
            import ipaddress
            try:
                ipaddress.IPv6Address(host)
            except ValueError as exc:
                raise ValueError("not a valid IPv6 host") from exc
            if parsed.scheme not in ("http", "https"):
                raise ValueError("not an http(s) URL with a valid host")
            return v
        host = host.rstrip(".")
        if host == "localhost":
            if parsed.scheme not in ("http", "https"):
                raise ValueError("not an http(s) URL with a valid host")
            return v
        labels = host.split(".")
        if all(lb.isdigit() for lb in labels):
            if len(labels) != 4 or any(int(lb) > 255 for lb in labels):
                raise ValueError("not a valid IPv4 host")
        elif len(labels) < 2 or \
                any(not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?", lb)
                    for lb in labels):
            raise ValueError("not an http(s) URL with a valid host")
        if parsed.scheme not in ("http", "https"):
            raise ValueError("not an http(s) URL with a valid host")
        return v
    if type_name == "uuid":
        if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", v):
            raise ValueError("not a canonical hyphenated UUID")
        return str(uuid.UUID(v))
    raise GateError(f"unknown type {type_name!r}")


def infer_type(values: list[str]) -> str:
    """Most specific type every non-empty value parses as."""
    present = [v for v in values if v.strip() != ""]
    if not present:
        return "empty"
    if all(v.strip().lower() in ("true", "false", "yes", "no") for v in present):
        return "bool"
    for candidate in ("int", "decimal", "bool", "date", "datetime",
                      "uuid", "email", "url"):
        try:
            for v in present:
                parse_value(v, candidate)
            return candidate
        except ValueError:
            continue
    return "string"


# --------------------------------------------------------------------------
# CSV reading
# --------------------------------------------------------------------------

def read_csv(path: str, delimiter: str = ",", encoding: str = "utf-8-sig") -> tuple[list[str], list[dict], list[int]]:
    """Return (header, rows-as-dicts, ragged row numbers).
    Fail closed on missing/empty/unparseable files and duplicate headers."""
    if len(delimiter) != 1 or delimiter in ('"', "\r", "\n"):
        raise GateError("delimiter must be a single character other than quote/newline")
    try:
        import codecs
        codecs.decode(b"", encoding)
    except (LookupError, TypeError, UnicodeError) as exc:
        raise GateError(f"unknown or non-text encoding: {encoding!r}") from exc
    p = Path(path)
    if not p.is_file():
        raise GateError(f"CSV file not found: {path} (fail closed)")
    try:
        with p.open(encoding=encoding, newline="") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError, LookupError) as exc:
        raise GateError(f"cannot read CSV as {encoding}: {path}: {exc}") from exc
    if not text.strip():
        raise GateError(f"CSV file is empty: {path} (fail closed)")
    csv.field_size_limit(16 * 1024 * 1024)
    try:
        reader = csv.reader(io.StringIO(text, newline=""),
                            delimiter=delimiter, strict=True)
        records = list(reader)
    except csv.Error as exc:
        raise GateError(f"CSV does not parse (bad quoting or oversized field?): {exc}") from exc
    # Drop fully-empty trailing lines only; blank lines in the middle
    # are ragged rows and must be reported, not silently skipped.
    while records and (records[-1] == []
                       or (records[-1] == [""] and len(records[0]) > 1)):
        records.pop()
    if not records:
        raise GateError(f"CSV file has no header row: {path} (fail closed)")
    header = records[0]
    if not header or all(h.strip() == "" for h in header):
        raise GateError("CSV header row is empty (fail closed)")
    if len(set(header)) != len(header):
        dupes = [h for h, c in Counter(header).items() if c > 1]
        raise GateError(f"CSV header has duplicate column names: {dupes} (fail closed)")
    rows: list[dict] = []
    ragged: list[int] = []
    for idx, record in enumerate(records[1:], start=2):
        if len(record) != len(header):
            ragged.append(idx)
            record = (record + [""] * len(header))[:len(header)]
        rows.append(dict(zip(header, record)))
    return header, rows, ragged


# --------------------------------------------------------------------------
# Validate
# --------------------------------------------------------------------------

def _record_unique(store, name, key, row_no, error, raw):
    seen = store.setdefault(name, {})
    if key in seen:
        error(row_no, name, "DUPLICATE_VALUE",
              f"value duplicates row {seen[key]} in a unique column", raw)
    else:
        seen[key] = row_no


def validate_csv(header: list[str], rows: list[dict], ragged: list[int],
                 schema: dict, max_errors: int = 100) -> dict:
    if max_errors < 1:
        raise GateError("max_errors must be at least 1")
    errors: list[dict] = []
    warnings: list[dict] = []
    total_errors = 0
    total_warnings = 0

    def error(row, column, rule, message, value=None):
        nonlocal total_errors
        total_errors += 1
        if len(errors) < max_errors:
            entry = {"row": row, "column": column, "rule": rule, "message": message}
            if value is not None:
                entry["value"] = mask(value)
            errors.append(entry)

    def warn(row, column, rule, message):
        nonlocal total_warnings
        total_warnings += 1
        if len(warnings) < max_errors:
            warnings.append({"row": row, "column": column,
                             "rule": rule, "message": message})

    columns = schema["columns"]
    by_name = {c["name"]: c for c in columns}
    null_tokens = set(schema.get("null_tokens", [""]))

    for col in columns:
        if col.get("required", True) and col["name"] not in header:
            error(None, col["name"], "MISSING_COLUMN",
                  "required column is absent from the CSV header")
    extra = [h for h in header if h not in by_name]
    for h in extra:
        if schema.get("allow_extra_columns", False):
            warn(None, h, "EXTRA_COLUMN", "column not in schema (allowed by policy)")
        else:
            error(None, h, "EXTRA_COLUMN",
                  "column not in schema and allow_extra_columns is false")
    for row_no in ragged:
        error(row_no, None, "RAGGED_ROW",
              "row has a different number of fields than the header")
    if "min_rows" in schema and len(rows) < schema["min_rows"]:
        error(None, None, "TOO_FEW_ROWS",
              f"{len(rows)} data rows, schema requires at least {schema['min_rows']}")
    if "max_rows" in schema and len(rows) > schema["max_rows"]:
        error(None, None, "TOO_MANY_ROWS",
              f"{len(rows)} data rows, schema allows at most {schema['max_rows']}")

    enum_keys = {
        col["name"]: {_unique_key(parse_value(v, col.get("type", "string")),
                                  col.get("type", "string"), False)
                      for v in col["enum"]}
        for col in columns if "enum" in col}
    unique_seen: dict[str, dict[str, int]] = {}
    composite_seen: dict[tuple, dict[tuple, int]] = {}
    for group in schema.get("composite_unique", []):
        composite_seen[tuple(group)] = {}
        for g in group:
            if g not in header:
                error(None, g, "MISSING_COLUMN",
                      "composite_unique column is absent from the CSV header; "
                      "the uniqueness check cannot run")

    for offset, row in enumerate(rows):
        row_no = offset + 2  # header is row 1
        for col in columns:
            name = col["name"]
            if name not in header:
                continue
            raw = row.get(name, "")
            if raw != raw.strip() and raw.strip() != "":
                warn(row_no, name, "WHITESPACE",
                     "value has leading/trailing whitespace")
            if raw.strip() in null_tokens:
                if not col.get("nullable", False):
                    error(row_no, name, "NULL_NOT_ALLOWED",
                          "empty/null value in a non-nullable column", raw)
                continue
            type_name = col.get("type", "string")
            try:
                value = parse_value(raw, type_name)
            except ValueError as exc:
                error(row_no, name, "TYPE_MISMATCH",
                      f"expected {type_name}: {exc}", raw)
                if col.get("unique"):
                    _record_unique(unique_seen, name,
                                   "raw:" + raw.strip().lower()
                                   if col.get("unique_case_insensitive")
                                   else "raw:" + raw.strip(),
                                   row_no, error, raw)
                continue
            if "enum" in col and _unique_key(value, type_name, False) \
                    not in enum_keys[name]:
                error(row_no, name, "ENUM_VIOLATION",
                      "value is not one of the allowed enum values", raw)
            if "min" in col and Decimal(str(value)) < Decimal(str(col["min"])):
                error(row_no, name, "BELOW_MIN",
                      f"value is below the minimum {col['min']}", raw)
            if "max" in col and Decimal(str(value)) > Decimal(str(col["max"])):
                error(row_no, name, "ABOVE_MAX",
                      f"value is above the maximum {col['max']}", raw)
            if "min_length" in col and len(raw.strip()) < col["min_length"]:
                error(row_no, name, "TOO_SHORT",
                      f"length {len(raw.strip())} is below min_length {col['min_length']}", raw)
            if "max_length" in col and len(raw.strip()) > col["max_length"]:
                error(row_no, name, "TOO_LONG",
                      f"length {len(raw.strip())} exceeds max_length {col['max_length']}", raw)
            if "pattern" in col and not re.fullmatch(col["pattern"], raw.strip()):
                error(row_no, name, "PATTERN_MISMATCH",
                      "value does not match the schema pattern", raw)
            if col.get("unique"):
                _record_unique(unique_seen, name,
                               _unique_key(value, type_name,
                                           bool(col.get("unique_case_insensitive"))),
                               row_no, error, raw)
        for group, seen in composite_seen.items():
            if any(g not in header for g in group):
                continue
            parts = []
            for g in group:
                gcol = by_name[g]
                graw = row.get(g, "")
                if graw.strip() in null_tokens:
                    parts.append("<null>")
                    continue
                try:
                    parts.append(_unique_key(
                        parse_value(graw, gcol.get("type", "string")),
                        gcol.get("type", "string"),
                        bool(gcol.get("unique_case_insensitive"))))
                except ValueError:
                    raw_key = "raw:" + graw.strip()
                    parts.append(raw_key.lower()
                                 if gcol.get("unique_case_insensitive") else raw_key)
            key = tuple(parts)
            if all(row.get(g, "").strip() in null_tokens for g in group):
                continue
            if key in seen:
                error(row_no, "+".join(group), "DUPLICATE_COMPOSITE",
                      f"combination duplicates row {seen[key]}")
            else:
                seen[key] = row_no

    decision = "FAIL" if total_errors else ("PASS_WITH_WARNINGS" if warnings else "PASS")
    return {
        "decision": decision,
        "rows": len(rows),
        "columns_in_file": header,
        "total_errors": total_errors,
        "errors_shown": len(errors),
        "errors_truncated": total_errors > len(errors),
        "errors": errors,
        "warnings": warnings,
        "total_warnings": total_warnings,
        "warnings_truncated": total_warnings > len(warnings),
        "schema_fingerprint": fingerprint(schema),
    }


# --------------------------------------------------------------------------
# Profile (privacy-safe: counts and ranges, never raw values)
# --------------------------------------------------------------------------

def profile_csv(header: list[str], rows: list[dict], ragged: list[int],
                show_ranges: bool = False) -> dict:
    columns = {}
    for name in header:
        values = [row.get(name, "") for row in rows]
        present = [v for v in values if v.strip() != ""]
        nulls = len(values) - len(present)
        inferred = infer_type(values)
        entry = {
            "rows": len(values),
            "nulls": nulls,
            "null_rate": round(nulls / len(values), 4) if values else None,
            "distinct": len({_unique_key(parse_value(v, inferred), inferred, False)
                             for v in present}) if inferred not in ("string", "empty")
                        else len(set(present)),
            "inferred_type": inferred,
        }
        if show_ranges and inferred in ("int", "decimal") and present:
            nums = [Decimal(v.strip()) for v in present]
            entry["min"] = str(min(nums))
            entry["max"] = str(max(nums))
        if show_ranges and inferred in ("date", "datetime") and present:
            entry["min"] = min(v.strip() for v in present)
            entry["max"] = max(v.strip() for v in present)
        columns[name] = entry
    return {"rows": len(rows), "ragged_rows": ragged, "columns": columns}


# --------------------------------------------------------------------------
# Schema diff: breaking vs compatible
# --------------------------------------------------------------------------

def diff_schemas(old: dict, new: dict) -> dict:
    validate_schema(old)
    validate_schema(new)
    breaking: list[str] = []
    compatible: list[str] = []
    old_cols = {c["name"]: c for c in old["columns"]}
    new_cols = {c["name"]: c for c in new["columns"]}

    for name in old_cols:
        if name not in new_cols:
            breaking.append(f"column removed: {name}")
    for name, col in new_cols.items():
        if name not in old_cols:
            if col.get("required", True):
                breaking.append(f"required column added: {name} "
                                "(existing files will not have it, nullable or not)")
            else:
                compatible.append(f"optional column added: {name}")
    for name in old_cols.keys() & new_cols.keys():
        o, n = old_cols[name], new_cols[name]
        ot, nt = o.get("type", "string"), n.get("type", "string")
        if ot != nt:
            if (ot, nt) in WIDENING:
                compatible.append(f"{name}: type widened {ot} -> {nt}")
            else:
                breaking.append(f"{name}: type changed {ot} -> {nt}")
        if not o.get("required", True) and n.get("required", True):
            breaking.append(f"{name}: became required")
        if o.get("nullable", False) and not n.get("nullable", False):
            breaking.append(f"{name}: became non-nullable")
        if not o.get("unique", False) and n.get("unique", False):
            breaking.append(f"{name}: uniqueness newly enforced")
        if "enum" in o and "enum" in n:
            def _enum_map(col):
                return {_unique_key(parse_value(v, col.get("type", "string")),
                                    col.get("type", "string"), False): v
                        for v in col["enum"]}
            old_map, new_map = _enum_map(o), _enum_map(n)
            removed = [old_map[k] for k in old_map.keys() - new_map.keys()]
            added = [new_map[k] for k in new_map.keys() - old_map.keys()]
            if removed:
                breaking.append(f"{name}: enum values removed: {sorted(removed)}")
            if added:
                compatible.append(f"{name}: enum values added: {sorted(added)}")
        elif "enum" not in o and "enum" in n:
            breaking.append(f"{name}: enum constraint newly added")
        elif "enum" in o and "enum" not in n:
            compatible.append(f"{name}: enum constraint removed")
        if not o.get("unique_case_insensitive", False) and \
                n.get("unique_case_insensitive", False):
            breaking.append(f"{name}: case-insensitive uniqueness newly enforced")
        if o.get("unique_case_insensitive", False) and \
                not n.get("unique_case_insensitive", False):
            compatible.append(f"{name}: case-insensitive uniqueness relaxed")
        if n.get("min", -math.inf) > o.get("min", -math.inf):
            breaking.append(f"{name}: minimum raised {o.get('min')} -> {n.get('min')}")
        elif n.get("min", -math.inf) < o.get("min", -math.inf):
            compatible.append(f"{name}: minimum lowered")
        if n.get("max", math.inf) < o.get("max", math.inf):
            breaking.append(f"{name}: maximum lowered {o.get('max')} -> {n.get('max')}")
        elif n.get("max", math.inf) > o.get("max", math.inf):
            compatible.append(f"{name}: maximum raised")
        if n.get("max_length", math.inf) < o.get("max_length", math.inf):
            breaking.append(f"{name}: max_length reduced")
        elif n.get("max_length", math.inf) > o.get("max_length", math.inf):
            compatible.append(f"{name}: max_length raised")
        if n.get("min_length", 0) > o.get("min_length", 0):
            breaking.append(f"{name}: min_length raised")
        elif n.get("min_length", 0) < o.get("min_length", 0):
            compatible.append(f"{name}: min_length lowered")
        if o.get("pattern") != n.get("pattern") and "pattern" in n:
            breaking.append(f"{name}: pattern added or changed (review manually)")
        elif "pattern" in o and "pattern" not in n:
            compatible.append(f"{name}: pattern removed")
        if o.get("required", True) and not n.get("required", True):
            compatible.append(f"{name}: no longer required")
        if not o.get("nullable", False) and n.get("nullable", False):
            compatible.append(f"{name}: became nullable")
        if o.get("unique", False) and not n.get("unique", False):
            compatible.append(f"{name}: uniqueness no longer enforced")
    if old.get("allow_extra_columns", False) and not new.get("allow_extra_columns", False):
        breaking.append("allow_extra_columns turned off")
    if not old.get("allow_extra_columns", False) and new.get("allow_extra_columns", False):
        compatible.append("allow_extra_columns turned on")
    if new.get("min_rows", 0) > old.get("min_rows", 0):
        breaking.append("min_rows raised")
    elif new.get("min_rows", 0) < old.get("min_rows", 0):
        compatible.append("min_rows lowered")
    if new.get("max_rows", math.inf) < old.get("max_rows", math.inf):
        breaking.append("max_rows lowered")
    elif new.get("max_rows", math.inf) > old.get("max_rows", math.inf):
        compatible.append("max_rows raised")
    old_null = set(old.get("null_tokens", [""]))
    new_null = set(new.get("null_tokens", [""]))
    if old_null - new_null:
        breaking.append(f"null tokens removed: {sorted(old_null - new_null)}")
    if new_null - old_null:
        if any(not c.get("nullable", False) for c in new["columns"]):
            breaking.append(
                f"null tokens added: {sorted(new_null - old_null)} "
                "(values that used to be data now read as null and fail "
                "non-nullable columns)")
        else:
            compatible.append(f"null tokens added: {sorted(new_null - old_null)}")
    if [c["name"] for c in old["columns"]] != [c["name"] for c in new["columns"]] \
            and set(old_cols) == set(new_cols):
        compatible.append("column order changed (validation is by name)")
    if old.get("name") != new.get("name") or old.get("version") != new.get("version"):
        compatible.append("schema name/version metadata changed")
    old_cu = {tuple(sorted(g)) for g in old.get("composite_unique", [])}
    new_cu = {tuple(sorted(g)) for g in new.get("composite_unique", [])}
    for group in new_cu - old_cu:
        breaking.append(f"composite uniqueness newly enforced: {'+'.join(group)}")
    for group in old_cu - new_cu:
        compatible.append(f"composite uniqueness removed: {'+'.join(group)}")
    if not breaking and not compatible and fingerprint(old) != fingerprint(new):
        compatible.append("schema changed in a way with no consumer impact "
                          "(defaults/metadata); fingerprints differ")

    decision = "BREAKING" if breaking else ("COMPATIBLE" if compatible else "IDENTICAL")
    return {"decision": decision, "breaking": breaking, "compatible": compatible,
            "old_fingerprint": fingerprint(old), "new_fingerprint": fingerprint(new)}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _emit(payload: dict, as_json: bool, human: str) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True) if as_json else human)


def main(argv: list[str] | None = None) -> int:
    class _Parser(argparse.ArgumentParser):
        def error(self, message):  # usage errors are gate errors: exit 1
            self.print_usage(sys.stderr)
            print(f"ERROR (fail closed): {message}", file=sys.stderr)
            raise SystemExit(EXIT_ERROR)

    parser = _Parser(
        prog="csv_contract.py",
        description="Offline CSV schema contract gate. Exit 0=pass, 2=warnings, 3=fail/breaking, 1=error (fail closed).")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    p = sub.add_parser("validate", help="Validate a CSV against a schema contract.")
    p.add_argument("csv")
    p.add_argument("--schema", required=True)
    p.add_argument("--delimiter", default=",")
    p.add_argument("--encoding", default="utf-8-sig")
    p.add_argument("--max-errors", type=int, default=100)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("profile", help="Privacy-safe profile: counts, null rates, inferred types.")
    p.add_argument("csv")
    p.add_argument("--delimiter", default=",")
    p.add_argument("--encoding", default="utf-8-sig")
    p.add_argument("--show-ranges", action="store_true",
                   help="include numeric/date min-max (raw values; off by default)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("diff", help="Classify schema changes as breaking or compatible.")
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("fingerprint", help="Print the canonical SHA-256 of a schema.")
    p.add_argument("schema")
    p.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            schema = load_schema(args.schema)
            header, rows, ragged = read_csv(args.csv, args.delimiter, args.encoding)
            result = validate_csv(header, rows, ragged, schema, args.max_errors)
            human = [f"decision: {result['decision']} "
                     f"({result['rows']} rows, {result['total_errors']} errors, "
                     f"{result['total_warnings']} warnings)"]
            for e in result["errors"]:
                human.append(f"  row {e['row']} [{e['column']}] {e['rule']}: {e['message']}"
                             + (f" value={e['value']}" if "value" in e else ""))
            for w in result["warnings"]:
                human.append(f"  row {w['row']} [{w['column']}] warning {w['rule']}: {w['message']}")
            if result["errors_truncated"]:
                human.append(f"  ... {result['total_errors'] - result['errors_shown']} more errors not shown")
            if result["warnings_truncated"]:
                human.append(f"  ... {result['total_warnings'] - len(result['warnings'])} more warnings not shown")
            _emit(result, args.json, "\n".join(human))
            return {"PASS": EXIT_PASS, "PASS_WITH_WARNINGS": EXIT_WARN,
                    "FAIL": EXIT_FAIL}[result["decision"]]

        if args.command == "profile":
            header, rows, ragged = read_csv(args.csv, args.delimiter, args.encoding)
            result = profile_csv(header, rows, ragged, show_ranges=args.show_ranges)
            human = [f"{result['rows']} rows, {len(header)} columns"
                     + (f", ragged rows: {ragged}" if ragged else "")]
            for name, c in result["columns"].items():
                line = (f"  {name}: type={c['inferred_type']} nulls={c['nulls']}/{c['rows']} "
                        f"distinct={c['distinct']}")
                if "min" in c:
                    line += f" min={c['min']} max={c['max']}"
                human.append(line)
            _emit(result, args.json, "\n".join(human))
            return EXIT_WARN if ragged else EXIT_PASS

        if args.command == "diff":
            result = diff_schemas(load_schema(args.old), load_schema(args.new))
            human = [f"decision: {result['decision']}"]
            human += [f"  BREAKING: {b}" for b in result["breaking"]]
            human += [f"  compatible: {c}" for c in result["compatible"]]
            _emit(result, args.json, "\n".join(human))
            return EXIT_FAIL if result["decision"] == "BREAKING" else EXIT_PASS

        if args.command == "fingerprint":
            schema = load_schema(args.schema)
            result = {"fingerprint": fingerprint(schema),
                      "name": schema.get("name"), "version": schema.get("version")}
            _emit(result, args.json, result["fingerprint"])
            return EXIT_PASS
    except GateError as exc:
        print(f"ERROR (fail closed): {exc}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
