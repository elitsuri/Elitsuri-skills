---
name: csv-schema-contract-gate
description: Stop a bad CSV import before it poisons a database, CRM, or automation — strict schema-contract validation (types, nulls, enums, ranges, patterns, single and composite uniqueness, ragged rows, row bounds) with privacy-masked error reports, a counts-only profiler with type inference and honest null-rate denominators, breaking-change detection between schema versions, and canonical schema fingerprinting. Offline, no API keys, no network.
version: 1.3.0
---

# CSV Schema Contract Gate

Use this skill whenever a CSV crosses a boundary: a client export
loaded into a CRM, a supplier feed into a shop, a spreadsheet into an
automation, a partner file into a warehouse. CSV failures are silent
by default — a renamed column, `1.0` in an integer id, a duplicate
email, an enum value nobody agreed on, a ragged row shifting every
field — and they surface weeks later as corrupt records.

This skill makes the contract explicit and checks the file against it
before anything loads. It never modifies the CSV and never prints raw
values: errors carry a masked preview (first character + length), so
reports are safe for CI logs and tickets.

## The hard gate: what is never done

- **No load on anything but exit 0.** `validate` exit `0` is PASS,
  `2` is PASS_WITH_WARNINGS (proceed only with warnings accepted),
  `3` is FAIL (do not load), `1` means the gate itself failed —
  missing file, unparseable CSV, typo in the schema — fail closed,
  load nothing. CLI usage errors are also exit `1`, never confused
  with warnings.
- **Strict types, no silent coercion.** `1.0` and `1e3` are not ints,
  `nan`/`inf` are not floats or decimals, `2026-02-30` is not a date,
  booleans are only true/false/yes/no/1/0. If a producer sends a
  different shape, the contract changes deliberately — the loader does
  not guess.
- **Schema typos fail closed.** Unknown keys at the top level or in a
  column, duplicate column names, `min > max`, a pattern that does
  not compile, an empty enum, `min` on a string column, a
  composite-unique group naming a missing column: all are gate errors
  (exit 1), because a typo must never silently weaken the contract.
- **Duplicates are data bugs.** Single-column uniqueness (optionally
  case-insensitive, for emails) and composite uniqueness are checked
  across the whole file, with the first-seen row named.
- **Structure is checked, not assumed.** Missing required columns,
  extra columns (unless the schema explicitly allows them), duplicate
  header names, ragged rows, blank lines mid-file, bad quoting, and
  row-count bounds all fail or warn explicitly. A UTF-8 BOM is
  tolerated; trailing blank lines are ignored.
- **Schema evolution is classified.** `diff` separates breaking
  changes (column removed, type narrowed, became required/non-nullable,
  enum values removed, bounds tightened, uniqueness newly enforced)
  from compatible ones (optional column added, type widened
  int→decimal→string, enum values added; date→datetime is breaking,
  because existing date values do not parse as datetimes). Breaking exits `3` so CI
  can block the merge. `fingerprint` gives a canonical SHA-256 to pin
  the exact contract a file was validated against.
- **Profiling without exposure.** `profile` reports rows, null counts
  and rates with denominators, distinct counts, and inferred type —
  never raw values (numeric/date min-max only behind the explicit
  `--show-ranges` opt-in), so it is safe on customer data. Masked
  error previews never reveal short values either.

## The flow

```text
agree the contract (schema JSON, in version control)
  -> profile   unknown file? see shape, nulls, inferred types first
  -> validate  PASS / PASS_WITH_WARNINGS / FAIL with masked errors
  -> load      only on PASS (or accepted warnings)
  -> diff      before changing the contract: breaking or compatible?
  -> fingerprint  record which contract version each load used
```

## Commands

Offline Python 3, standard library only:

```bash
S=scripts/csv_contract.py
python3 $S validate examples/orders.csv --schema examples/orders.schema.json
python3 $S validate examples/orders_bad.csv --schema examples/orders.schema.json  # exit 3
python3 $S profile  examples/orders.csv
python3 $S diff     examples/orders.schema.json examples/orders_v2.schema.json
python3 $S fingerprint examples/orders.schema.json
python3 $S validate data.tsv --schema schema.json --delimiter $'\t' --json
```

Schema format, every rule, and the exit-code contract are in
`docs/protocol.md`. Worked examples in `examples/`, checklists in
`templates/`.

## Limits, stated plainly

- Types are `string, int, float, decimal, bool, date, datetime,
  email, url, uuid`. Email/URL checks are shape checks, not
  deliverability or reachability checks.
- Uniqueness and profiling hold distinct values in memory; this is a
  contract gate for import-sized files, not a streaming engine for
  multi-gigabyte dumps.
- It validates the file you have, not the producer's intentions. Pair
  it with a contract test on the producer side when you control both.
