# Protocol

## Exit codes

| Code | Meaning | Caller action |
|---|---|---|
| 0 | PASS / COMPATIBLE / IDENTICAL | May load / merge |
| 2 | PASS_WITH_WARNINGS | Proceed only with warnings accepted |
| 3 | FAIL / BREAKING | Do not load / do not merge |
| 1 | Gate error (missing/unparseable input, schema typo, CLI usage) | Fail closed; load nothing |

## Schema format

```json
{
  "name": "orders",
  "version": "1",
  "allow_extra_columns": false,
  "min_rows": 1,
  "max_rows": 100000,
  "null_tokens": ["", "NULL", "N/A"],
  "composite_unique": [["region", "order_no"]],
  "columns": [
    {"name": "id", "type": "int", "unique": true, "min": 1},
    {"name": "email", "type": "email", "unique": true,
     "unique_case_insensitive": true},
    {"name": "amount", "type": "decimal", "min": 0, "max": 10000},
    {"name": "status", "type": "string", "enum": ["new", "paid"]},
    {"name": "note", "type": "string", "required": false,
     "nullable": true, "max_length": 500}
  ]
}
```

Column keys: `name` (required), `type` (default `string`; one of
string/int/float/decimal/bool/date/datetime/email/url/uuid),
`required` (default true — column must be present), `nullable`
(default false — empty/null-token values allowed), `unique`,
`unique_case_insensitive`, `enum` (matched on the normalized parsed value), `min`/`max`
(numeric types only), `min_length`/`max_length`, `pattern` (full
match). Unknown keys anywhere, duplicate names, inverted bounds,
non-compiling patterns, empty/duplicate enums, and composite groups
naming unknown columns are gate errors (exit 1).

## Validation rules

`MISSING_COLUMN`, `EXTRA_COLUMN` (warning if `allow_extra_columns`),
`RAGGED_ROW`, `TOO_FEW_ROWS`, `TOO_MANY_ROWS`, `NULL_NOT_ALLOWED`,
`TYPE_MISMATCH`, `ENUM_VIOLATION`, `BELOW_MIN`, `ABOVE_MAX`,
`TOO_SHORT`, `TOO_LONG`, `PATTERN_MISMATCH`, `DUPLICATE_VALUE`,
`DUPLICATE_COMPOSITE`; warning: `WHITESPACE` (leading/trailing).
Row numbers count the header as row 1, matching spreadsheet display.
Errors show a masked value (`a***(13 chars)`; values of 2 characters
or fewer are masked completely), never the raw value. Uniqueness is
judged on the normalized parsed value (`01` = `1`, `1.0` = `1.00`,
bool `true` = `yes`, UUID casing ignored), including in composite
keys. Decimal bounds compare exactly (`0.1` meets `min: 0.1`).
`--max-errors` caps how many errors are listed; `total_errors` always
counts all of them and `errors_truncated` says if the list was cut.

Strict parsing: int is `[+-]?digits` only (`1.0`, `1e3` fail);
float/decimal reject `nan`/`inf`; bool is true/false/yes/no/1/0;
date is a real `YYYY-MM-DD`; datetime is ISO-8601; email/URL/UUID are
shape checks. A UTF-8 BOM is tolerated; duplicate header names, bad
quoting, an empty file, and a missing file are exit 1. Blank lines in
the middle of the file are ragged rows; trailing blank lines are
ignored (a trailing `,` row is a real row of empty fields, not a
blank line). `--delimiter` takes one character (tab via `$'\t'`);
`--encoding` defaults to UTF-8 with BOM tolerance and accepts e.g.
`latin-1` for legacy Excel exports.

## Profile

Per column: row count, null count and `null_rate` (nulls/rows),
distinct non-null count, inferred type (most specific type every
non-null value parses as: int, decimal, bool, date, datetime, uuid,
email, url, else string; `empty` if all null). No raw values are
emitted; numeric/date min-max appear only with `--show-ranges`. Ragged rows
are listed and make the exit code 2.

## Diff classification

Breaking: column removed; required column added (nullable or not —
existing files will not have it); type
change that is not a widening (widenings: int→float/decimal/string,
float→decimal/string, decimal/bool/date/datetime/email/url/uuid→
string); became required; became non-nullable;
uniqueness or composite uniqueness newly enforced; enum values
removed or enum newly added; min raised / max lowered / length bounds
tightened; pattern added or changed; `allow_extra_columns` turned
off; row bounds tightened. Compatible: optional column
added, type widened, enum values added. Decision is `BREAKING`
(exit 3), `COMPATIBLE`, or `IDENTICAL`.

## Fingerprint

SHA-256 of the canonicalized schema: key order, explicit-vs-omitted
defaults, enum order, and `1` vs `1.0` do not matter; any semantic
change changes the fingerprint. `diff` never reports IDENTICAL when
fingerprints differ — every change is classified breaking or
compatible, including relaxations. Adding a null token is breaking
when any column is non-nullable (former data values now read as
null); with every column nullable it is compatible. Record it with each load so "which
contract was this file checked against?" always has an answer.
