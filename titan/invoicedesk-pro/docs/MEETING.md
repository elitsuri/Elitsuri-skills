# InvoiceDesk Pro — Team Decision Log

This file is a decision log, not a transcript. It records the roles,
the decisions taken while building version 1.0.0, the rationale for
each, and the alternatives that were considered and rejected. It
contains no verbatim quotes: nothing here should be read as a record of
anyone's exact words.

## Roles

The work was split across parallel builders against a contract frozen
before implementation began ([SPEC.md](SPEC.md)):

- **Lead** — froze the integration contract, owns final verification,
  the numbers in [REPORT.md](REPORT.md), and release decisions.
- **Builder A (domain and store)** — validated dataclasses, money
  arithmetic, SQLite schema, transactions, numbering, audit log.
- **Builder B (services and reports)** — lifecycle rules, derived
  summaries, dashboard, recurring generation, demo seeding, Markdown
  reports.
- **Builder C (CSV and web)** — import/export with formula-injection
  guards, and the token-authenticated web UI.
- **Builder D (CLI, packaging, docs)** — command-line interface, test
  suite for the CLI, `pyproject.toml`, Dockerfile, CI, examples, and
  the documentation set including this log.

Each builder owned an exclusive file set and coded strictly to the
contract signatures, so parallel work could not collide.

## Decisions

### 1. Freeze the contract before writing code

Decision: write SPEC.md first, with exact module boundaries, function
signatures, error hierarchy, money representation, and CLI surface;
builders implement against it in parallel.

Rationale: parallel builders need stable seams. The contract made
integration a matter of matching signatures rather than negotiating
mid-flight.

Rejected: building sequentially layer by layer (slower, and interface
drift would surface late); letting each builder design their own API
(guaranteed integration friction).

### 2. Integer cents and basis points, half-up per line

Decision: all money is integer cents, all rates integer basis points,
rounding half-up applied per line (discount, then tax on the net).

Rationale: exact, reproducible totals with no floating-point drift;
per-line rounding matches how line items are printed and disputed.

Rejected: floats with display rounding (silent total mismatches);
decimal strings in storage (coercion bugs); rounding only at document
level (line amounts would not sum to the printed total).

### 3. Derived paid / partially-paid / overdue status

Decision: store only the lifecycle status; derive payment status from
payments, issued credits, balance, and due date at read time.

Rationale: a stored status can disagree with the money; a derived one
cannot. The summary object is the single source of truth for balances.

Rejected: updating a stored status on every payment/credit/void (more
write paths, more ways to drift, and overdue still needs a clock).

### 4. Recurring generation creates drafts, never auto-issues

Decision: `generate_due` creates draft invoices (capped at 24 periods
per template per call, idempotent via a unique index) and advances the
schedule; a human reviews and issues.

Rationale: billing a client is an outward-facing act; a scheduler bug
should produce drafts to delete, not invoices to credit. The cap
prevents a long-dormant template from flooding the database.

Rejected: auto-issue on generation (unsafe default); one invoice per
run regardless of missed periods (silently skips billing periods).

### 5. Credit notes are documents, not negative payments

Decision: credit notes have their own lifecycle and numbering, target
one issued invoice, are capped at the invoice gross minus prior
credits, and can be voided to free the amount.

Rationale: mirrors real accounting practice and gives clients a
document to reference; the cap prevents over-crediting.

Rejected: negative payment rows (no document, no cap, confusing
statements); editing the issued invoice (destroys the audit trail).

### 6. Zero dependencies, standard library only

Decision: Python 3.11+ stdlib for everything, including the web server
(`http.server`) and tests (`unittest`).

Rationale: install is trivial, supply-chain surface is the interpreter
alone, and the product keeps working without a package index.

Rejected: a web framework and ORM (faster to write, but adds dependency
and upgrade burden disproportionate to a local tool).

### 7. Web token only from the environment, loopback Host allowlist

Decision: `INVOICEDESK_TOKEN` is the sole token source (minimum 16
characters, constant-time compare, session cookie after login); the
Host header must be loopback (or the explicitly bound host), including
in Docker.

Rationale: flags leak into shell history and process lists, URLs leak
into logs; the Host allowlist blunts DNS-rebinding against a loopback
server. The Docker consequence (publish on host loopback or front with
a proxy) is documented rather than silently weakening the check.

Rejected: `--token` flag; token in a config file; trusting any Host
header when bound to a wildcard address.

### 8. CSV formula-injection guard with round-trip preservation

Decision: export prefixes formula-like cells with a quote; import
strips exactly that quote; wrong headers are hard errors, bad rows are
collected while good rows import.

Rationale: exported billing data will be opened in spreadsheets, where
a client name must never become a formula; round-trip preservation
keeps the guard from corrupting legitimate values.

Rejected: rejecting formula-like values on entry (punishes legitimate
names); silent per-file failure on the first bad row (hostile to large
imports).

### 9. CLI exit codes 0 / 1 / 2 with `Error:` prefix, no tracebacks

Decision: success 0, domain errors 1, usage errors 2; every error is
one `Error: ...` line on stderr.

Rationale: scripts can distinguish "fix your command" from "the
business rule said no"; operators never see stack traces.

Rejected: argparse defaults (usage errors without the prefix, and
`SystemExit` leaking into in-process tests); a single non-zero code for
all failures.

### 10. CLI creates recurring templates via the store signature

Decision: template creation in the CLI calls the contract-fixed
`store.add_template(template, lines)` rather than the service layer,
whose `create_template` signature the contract left unspecified.

Rationale: coding to a guessed signature risks an integration break;
the store path still runs full domain validation. Recorded here as a
known contract ambiguity, resolved in favor of the frozen signature.

Rejected: guessing a service signature; editing another builder's
files to force one.

### 11. Reports are Markdown, escaped, grouped by currency

Decision: all reports return Markdown strings with user text escaped
against link/image/HTML injection, totals grouped per currency.

Rationale: Markdown renders anywhere, diffs well, and needs no PDF
toolchain; escaping closes a stored-injection hole through client
names; mixing currencies would produce meaningless sums.

Rejected: HTML reports from the report layer (the web UI already
renders HTML); PDF generation (dependency and layout burden); summing
across currencies with a footnote (a wrong number with a footnote is
still wrong).

### 12. Demo data fictional, labelled, idempotent

Decision: seeded demo records and `examples/demo-data.json` are
invented, labelled fictional in the data itself, and seeding twice
changes nothing (detected via a demo marker).

Rationale: evaluators need realistic data; nobody should mistake it
for real billing or duplicate it by re-running a command.

Rejected: realistic-looking unlabelled data; seeding that appends on
every run.

### 13. Verification numbers are filled from real runs only

Decision: [REPORT.md](REPORT.md) ships with structure complete and
every numeric result marked TBD-pending-verification until the lead
runs the suite and records actual outcomes.

Rationale: a report written before verification must not fabricate
test counts, timings, or coverage. Placeholders make the gap visible
instead of papering over it.

Rejected: estimating expected numbers; omitting the report until the
end (the structure itself is reviewable now).

## Open items for the lead

- Run the full suite on Python 3.11 and 3.12, then fill REPORT.md with
  the verified counts and outcomes.
- Confirm the service-layer `create_template` signature; if it becomes
  part of the contract, the CLI can switch from the store path.
- Decide whether converting a quote twice should warn in the UI; 1.0.0
  permits it and documents the risk.
