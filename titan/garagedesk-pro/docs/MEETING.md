# GarageDesk Pro - Team Meeting Transcript

Date: 2026-12-19. Product: GarageDesk Pro, local-first management
software for small auto workshops and garages.
Price decision: $49 one-time.

Participants (real build team for this run): Lead (specification,
integration, documentation, packaging, release), Builder A (core:
errors/domain/store), Builder B (services), Builder C (reports/CSV),
Builder D (CLI/web), QA (verification), Independent Reviewer
(security/correctness audit), Fixer (review findings).

## Kickoff (Lead)

Lead: The catalog already covers clinics, hotels, fleets, pharmacies,
childcare, and general repair shops. The uncovered, high-pain niche
is the auto workshop: lift/mechanic double-booking, verbal estimates
that get disputed, parts leaving the shelf unbilled, no warranty
record on delivery, and service reminders that depend on memory.
One bounded deliverable this run: a complete product, tested,
reviewed, packaged, pushed, and listed. Python standard library
only, SQLite, integer cents, English documentation only, fictional
demo data only. The interface contract is docs/SPEC.md; each builder
owns disjoint files so the team can work in parallel without merge
conflicts.

## Builder reports

Builder A (core): Delivered errors, domain validators, and the
SQLite store: 16 tables, seeded settings (18% VAT, labor rate,
warranty terms), CHECK constraints mirroring the domain enums, a
partial unique index guaranteeing one non-void charge per work
order, BEGIN IMMEDIATE transactions with nested savepoints.
Decisions: money parsing is strict (no thousands separators or
scientific notation, floats via Decimal so 19.99 is exact and 1.005
is rejected); one/all return plain dicts so services never leak
sqlite Row objects. 90 tests passing.

Builder B (services): Delivered the full business layer: plate
normalization with duplicate rejection, half-open appointment
conflict checks per mechanic/bay/vehicle inside the transaction,
work-order lifecycle, estimate approval that copies lines and
consumes part stock atomically (a shortage copies nothing), labor
lines with fractional hours and per-mechanic rates, billing with
discount and VAT, payments that can never overpay, automatic
warranty on delivery, service-due by date and odometer, fictional
demo data with relative dates. 123 tests passing.

Builder C (reports/CSV): Delivered dashboard, pipeline, workload,
bay utilization, revenue, arrears, parts, statement, vehicle
history, service-due, and warranty reports, plus CSV export/import
for all 16 tables. Decision: the formula-injection guard is
reversible (export prefixes a quote, import strips exactly one),
so values round-trip byte-for-byte while spreadsheets stay safe.
Import is atomic; a full snapshot restores into a fresh database.
75 tests passing.

Builder D (CLI/web): Delivered 51 CLI subcommands (global --db
before the subcommand) and the local web interface: token auth with
HttpOnly SameSite=Strict cookie, Bearer support, Host allowlist on
loopback, CSRF HMAC on POSTs, strict security headers, 64 KiB body
cap, HTML escaping everywhere. Decision: wo-status delivered routes
to the delivery service so odometer and warranty side effects
always run. 64 tests passing, including real-HTTP checks.

## QA and independent review

QA: Conditional pass. Money hand-checked to the cent (subtotal
399.98, discount 40.00, VAT 64.80, total 424.78). Defects found:
billed work orders remained mutable, cancelling leaked part stock,
CSV import did not validate charge arithmetic, revenue period basis
was misleading, CLI labels misstated units, zero-total charges
stuck unpaid.

Independent Reviewer: NO-GO. Critical: a billed work order could be
mutated or cancelled while its charge stayed live and collectible.
High: CSV import bypassed service invariants (including stock
inflation via line removal), estimate approval lost the discount
and ignored expiry, warranty claims could omit the odometer and
backdate, cancelling leaked stock. Mediums covered zero-total
charges, odometer rollback, unbounded integers, duplicate payments,
read_snapshot committing writes, web hardening gaps, and inactive
entities remaining usable. Concurrency races (8 racers each on
appointments, stock, billing, payments, estimate approval) all
resolved to exactly one winner; web auth, CSRF, escaping, and money
handling verified good.

Fixer: Fixed every finding with 65 new regression tests: billed
work orders are frozen until the charge is voided; CSV import
enforces charge/payment/appointment/warranty/uniqueness invariants
atomically and stock restore is capped by the movement ledger;
estimate discount carries into billing, expiry is enforced, lines
freeze once sent, warranty eligibility is preserved; warranty
claims check the vehicle odometer and claim date; cancelling
restores stock; zero-total charges are born paid; odometer rollback
is rejected; integers are capped; duplicate payments and second
approved estimates are rejected; read_snapshot always rolls back;
web Host allowlist covers wildcard binds, IPv6 works, chunked and
duplicate Content-Length are rejected, threads and sockets are
bounded; inactive entities are rejected; revenue is billed by
period month with the basis documented; CLI labels state correct
units. Final suite: 417 tests passing, verified by the lead.

## Decisions log

- $49 one-time price; local-first, no cloud account, no subscription.
- One non-void charge per work order, enforced by a partial unique
  index and by freezing lines once billed.
- Estimate approval is atomic: lines, stock, discount, and status
  move together or not at all.
- Stock restore is ledger-capped: removal or cancellation can never
  create inventory that was not consumed.
- No prebuilt EXE: the build machine is Linux; build-exe.bat
  produces one on Windows via PyInstaller.
- Operations tool only: not legal, tax, or regulatory advice; not a
  certified tax-invoice system.
