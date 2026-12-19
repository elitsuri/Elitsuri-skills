# CleaningDesk Pro - Team Meeting Transcript

Date: 2026-12-19. Product: CleaningDesk Pro, local-first management
software for small cleaning-services companies.
Price decision: $49 one-time.

Participants (real build team for this run): Lead (specification,
integration, documentation, packaging, release), Builder A (core:
errors/domain/store), Builder B (services), Builder C (reports/CSV),
Builder D (CLI/web), QA (verification), Independent Reviewer
(security/correctness audit), Fixer (review findings).

## Kickoff (Lead)

Lead: The catalog already covers clinics, hotels, fleets, pharmacies,
childcare, garages, and general repair shops. The uncovered niche is
the cleaning-services company: cleaners double-booked across sites,
recurring contracts re-entered by hand, no idea whether a site is
profitable after labor and supplies, completed work billed late, and
quality complaints with no record. One bounded deliverable this run:
a complete product, tested, reviewed, packaged, pushed, and listed.
Python standard library only, SQLite, integer cents, English
documentation only, fictional demo data only. The interface contract
is docs/SPEC.md; each builder owns disjoint files so the team can
work in parallel without merge conflicts.

## Builder reports

Builder A (core): Delivered errors, domain validators, and the
SQLite store: 13 tables, seeded settings (18% VAT, payment terms),
CHECK constraints mirroring the domain enums, partial unique indexes
for generated jobs and one non-void charge per job, BEGIN IMMEDIATE
transactions with nested savepoints, thread-serialized access for
the web layer. Decisions: money parsing is strict (no thousands
separators or scientific notation, floats via Decimal so 19.99 is
exact); format_money preserves sign for profit figures. 74 tests
passing.

Builder B (services): Delivered the business layer: conflict-safe
assignment (cleaner and site half-open overlap, daily minutes cap,
all checked inside the write transaction), idempotent recurring-plan
job generation with checklist snapshots, job lifecycle with terminal
lockout, supplies that can never go negative, inspections and
issues, billing with discount-before-VAT and overpayment protection,
fictional demo seed. Decision: a generated occurrence clashing with
an unrelated site job is skipped and counted, not batch-aborting.
45 tests passing.

Builder C (reports/CSV): Delivered dashboard, schedule, workload,
revenue by month, arrears aging, site profitability, quality, and
client statement reports, plus CSV export/import for all 13 tables
and full snapshot restore. Decision: the formula-injection guard is
generalized over leading-quote runs so values like "'+x" round-trip
byte-for-byte while spreadsheets stay safe. 24 tests passing.

Builder D (CLI/web): Delivered 44 CLI subcommands (global --db before
the subcommand) and the local web dashboard: token auth with
HttpOnly SameSite=Strict cookie or Bearer header, Host allowlist,
CSRF tokens on POST forms, security headers, 1 MiB body cap, full
HTML escaping. Decision: in path mode each web request opens its own
Store so no SQLite connection crosses threads. 32 tests passing.

## QA report

QA: 175/175 tests pass. End-to-end CLI verified with hand-checked
VAT (350.00 + 18% = 413.00) and profitability arithmetic, demo data,
idempotent generation, English-only and privacy scans clean, web
smoke test passed. But release as documented fails: the documented
snapshot restore command does not exist in the CLI, --checklist
"A,B,C" creates one combined label instead of four items, guide
example IDs are internally inconsistent, and profitability counts
VAT-inclusive totals as revenue.

## Independent review

Reviewer: NO-GO until four medium findings are fixed. Concurrency
invariants held under real multi-process races (8 processes:
overlapping assignment, double payment, double billing, stock
consumption, void-vs-pay, generation - exactly one winner each).
Auth, CSRF, XSS, and SQL injection held under raw-socket attacks.
Findings: CSV import accepts semantically corrupt billing data
(wrong charge totals, impossible dates) that then settles for the
wrong amount; huge numbers crash CLI/web handlers with tracebacks;
non-ASCII credentials crash the web handler; opening a Store needs
the write lock so a locked DB hangs then crashes every request.
Plus weak-token acceptance, malformed Host parsing, keep-alive
desync, CLI wrong-database footguns, and assorted lows.

## Fix round

Fixer: All QA and review findings fixed, 52 regression tests added,
227/227 passing. Snapshot restore implemented in the CLI, checklist
comma-splitting, guide rewritten with consistent IDs and verified by
running it end to end, profitability now net of VAT. Import runs a
semantic invariant check inside the transaction and rolls back
corrupt data; money/int caps in the domain layer; byte-wise token
comparison; Store opens read-only-safe when the schema exists;
minimum token length, login rate limiting, strict Host grammar,
connection close on unread bodies, --db conflict detection, export
overwrite protection, and the assorted lows.

Lead: Verified independently - 227/227 tests, English-only,
privacy-clean. Approved for packaging, GitHub push, and marketplace
listing at $49.
