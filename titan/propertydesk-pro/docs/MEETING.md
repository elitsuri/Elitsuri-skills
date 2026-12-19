# PropertyDesk Pro — Team Decision Log

This is the decision log of the team that built PropertyDesk Pro
v1.0.0. It records who was responsible for what, the decisions that
shaped the product, the rationale behind each one, and the
alternatives that were considered and rejected. It is a log of
decisions and reasoning, not a transcript; no verbatim quotes are
attributed to anyone.

## Team and responsibilities

| Role | Responsibility |
| --- | --- |
| Product lead | Scope, product requirements, the integration contract (`SPEC.md`), integration, release |
| Builder A | `domain.py`, `errors.py`, `store.py` and their tests — validated value objects and SQLite persistence |
| Builder B | `services.py`, `reports.py` and their tests — lease/payment rules, arrears and P&L math, Markdown reports |
| Builder C | `io_csv.py`, `web.py` and their tests — CSV interchange and the token-authenticated web UI |
| Builder D | `cli.py`, packaging (`pyproject.toml`, `Dockerfile`, `Makefile`, CI), documentation, and CLI tests |
| QA | Independent end-to-end test pass over the integrated product |
| Independent reviewer | Pre-release gate: contract compliance, security requirements, documentation accuracy |
| Fixer | Addressing QA/reviewer findings before release |

Working method: the product lead froze the contract in `SPEC.md`
(module boundaries, signatures, bounds, invariants) before parallel
work started, so builders could code against signatures rather than
each other's implementations. Each builder owned their files
exclusively; cross-boundary needs were resolved by clarifying the
contract, not by editing another builder's files. QA and the
independent reviewer worked only after integration, against the
contract as the reference. The established patterns of the sibling
product FleetDesk Pro (security posture, CSV guards, web auth, CLI
style) were the reference implementation where the contract said so.

## Review outcome and fix round

This section records what actually happened after integration, in
order; nothing below was complete before the pass it names ran.

1. **QA pass (completed):** an independent end-to-end test pass
   over the integrated product; the suite stood at 358 tests, all
   passing.
2. **Independent review (completed):** a pre-release review
   returned NO-GO with one high-severity finding (lease
   check-then-write sequences were not atomic across connections,
   so concurrent activations could double-let a unit), five
   medium findings (lone-surrogate text leaking encoding errors,
   web slow-loris exposure, a documented example token that was a
   valid published credential, silent money duplication on CSV
   payment re-import, and arrears charges due outside the
   lease term), and six low findings
   (huge-integer formatting leaks, keep-alive body poisoning,
   draft-lease ending freeing a unit, a missing LICENSE file,
   scale documentation, and reverse-proxy/backup documentation).
3. **Fix round (completed after the review):** the fixer addressed
   every finding - a re-entrant `BEGIN IMMEDIATE` store transaction
   spanning the lease/maintenance/seed check-then-write sequences
   and CSV/web create-plus-status, surrogate rejection in domain
   validation with per-row CSV errors and HTTP 400, web socket
   timeout and connection cap, placeholder example tokens with
   generation instructions, exact-duplicate payment detection on
   CSV import, schedule due dates clamped into the lease term,
   and the low-severity items - and added regression tests in
   `tests/test_regressions.py`, keeping the full suite green. The
   decisions below were updated where the fix round changed
   behaviour (notably decisions 3 and 5).

## Decisions

### 1. Standard library only, single SQLite file

- **Decision:** Python 3.11+ standard library only; zero third-party
  dependencies; one SQLite database file; WAL mode; foreign keys
  on; busy timeout.
- **Rationale:** The target operator is a small landlord running a
  shop or home computer, not a platform team. Zero dependencies
  means install is copying a folder, there is no supply chain to
  patch, and backup is copying one file. SQLite gives real
  transactions, which the lease-overlap rule needs. Tenant data
  staying on the operator's machine is a selling point, not a
  limitation.
- **Rejected:** A web framework + ORM (install/upgrade burden,
  dependency risk); a hosted property platform (accounts,
  subscriptions, tenant data leaving the premises); JSON-file
  storage (no atomic check-then-activate).

### 2. Integer cents for money, no assumed currency

- **Decision:** Money is integer cents (`*_cents`), bounded, in
  storage, CSV, JSON, and CLI flags (`--monthly-rent-cents 120000`
  = 1200.00). Floats never carry money. Display formatting produces
  a bare decimal (`1234.56`) with no currency symbol.
- **Rationale:** Arrears and P&L figures must be exact and
  auditable; integer arithmetic keeps them so. A currency symbol
  would be wrong for most of the world and is presentation, not
  data. Bounds keep absurd values out at every boundary.
- **Rejected:** Float amounts (rounding drift); `Decimal`
  end-to-end (heavier at every boundary: SQL, CSV, CLI, JSON); a
  decimal-string CLI flag such as `--rent 1200.00` (a second money
  grammar to validate, and inconsistent with sibling products);
  storing a currency code per property (scope creep for v1).

### 3. Full-month rent charges, no proration

- **Decision:** The rent schedule charges the full monthly rent for
  every period from the start month to the end month, due on
  `rent_due_day` clamped into the lease term `[start_on, end_on]`
  (clamping added in the fix round: a charge is never due before
  the lease starts or after it ends). Partial first/last months
  are not prorated, and ended/terminated leases accrue to the
  contractual `end_on`.
- **Rationale:** It is the simplest rule that matches how many
  small-landlord agreements actually read ("rent is due monthly"),
  it is deterministic and easy to explain in a balance dispute, and
  the operator can always record an adjusted first payment. The
  decision is documented in the README, user guide, and PRD so it
  is never a surprise.
- **Rejected:** Daily proration of partial months (multiple
  defensible conventions — actual/actual, 30-day month — and every
  balance becomes an argument); charging from the start date's
  anniversary instead of calendar periods (breaks period-based
  payment matching and P&L).

### 4. Rent due day capped at 28

- **Decision:** `rent_due_day` is 1–28.
- **Rationale:** The due date then exists in every month including
  February, so the schedule needs no clamping rule and no
  month-specific surprises.
- **Rejected:** Allowing 29–31 with clamping to month end (a lease
  "due on the 31st" silently becomes due on the 28th in February,
  which reads as a bug in arrears output).

### 5. Overlap protection on activation, drafts exempt

- **Decision:** Activating a lease fails with `ConflictError` if
  another active lease on the same unit overlaps the term
  (inclusive dates), if the tenant or property is archived, or if
  the unit is in maintenance. Draft leases skip these checks and do
  not change unit status; activation marks the unit occupied,
  ending an active lease frees it, and ending a draft never
  touches unit status. Since the fix round the check, the write,
  and the unit-status update run in one `BEGIN IMMEDIATE`
  transaction, so the rule also holds against concurrent writers
  on other connections.
- **Rationale:** Double-letting a unit is the classic small-landlord
  disaster and must be impossible through every interface. But
  preparing a renewal before the current lease ends is a legitimate
  workflow, so the check belongs at activation, not at drafting.
  Inclusive overlap matches how dates are read in agreements: a
  lease ending on the 31st and another starting on the 31st do
  overlap.
- **Rejected:** Checking overlap at creation for all leases (blocks
  renewal preparation); half-open `[start, end)` semantics
  (surprising with date-only values); allowing overlap with a
  warning (warnings get ignored; the invariant is the product).

### 6. Payments carry an explicit rent period

- **Decision:** Every payment records the rent period it covers
  (`YYYY-MM`), defaulting to the month paid, validated to lie
  within the lease term's periods. Draft leases cannot receive
  payments. Overpayment is allowed and becomes a credit balance.
- **Rationale:** "Paid late for March" and "paid early for April"
  are different facts; the period is what P&L and arrears reasoning
  need, while the paid date is what balance-as-of needs. Keeping
  both makes each report honest. Refusing payments on drafts
  prevents money attaching to a lease that may never activate.
- **Rejected:** Deriving the period always from the paid date
  (early/late payments corrupt monthly P&L); allocating payments
  automatically to oldest arrears (hidden magic the operator cannot
  audit); rejecting overpayment (tenants do pay ahead).

### 7. Balances are as-of computations, never stored

- **Decision:** Expected, paid, balance, and arrears are computed
  from the schedule and payments for a given `as_of` date; nothing
  derived is persisted.
- **Rationale:** Any historical view is reproducible, backdated
  payments correct every report automatically, and there is no
  cached figure to drift from the records. Portfolio sizes in scope
  make the computation trivially cheap.
- **Rejected:** Stored running balances (drift, migration pain,
  un-auditable); nightly snapshot tables (complexity for no user
  benefit at this scale).

### 8. CSV scope: properties, units, tenants, payments

- **Decision:** CSV covers those four entities with exact headers,
  formula-injection guards, size/row bounds, and per-row errors.
  Leases, maintenance, and expenses are CLI/web only in v1. Import
  ignores file ids for properties/tenants but treats
  `units.property_id` and `payments.lease_id` as references to
  existing rows; payments import through the full service rules.
- **Rationale:** These are the entities operators actually bulk-load
  from spreadsheets (portfolio structure, tenant lists, payment
  history). Leases carry activation semantics that a flat file
  expresses badly; forcing them through the service layer keeps the
  overlap invariant absolute. Partial import with row errors beats
  all-or-nothing for real-world messy files.
- **Rejected:** Full-database CSV round-trip (false promise while
  leases are excluded; the `.db` file is the backup); remapping
  lease ids on payment import (silent mis-attachment of money);
  trusting spreadsheet cell content (formula injection into the
  operator's own spreadsheet is a real attack path).

### 9. Web token via environment only, fail closed off-loopback

- **Decision:** The token comes from `PROPERTYDESK_TOKEN` (or
  `--token-env VAR`), never from argv, never from a URL. Loopback
  with no token generates one and prints it once to stderr; any
  non-loopback bind without an operator token refuses to start.
  Browser login exchanges the token for a server-side session
  cookie; cookie POSTs need a CSRF token.
- **Rationale:** argv leaks into shell history and process listings;
  URLs leak into logs and browser history. The loopback generated
  token keeps first-run friction low without ever exposing a
  network bind under a credential the operator did not choose.
  These patterns were carried over from FleetDesk Pro unchanged.
- **Rejected:** `--token` flag (leakage); user accounts/passwords
  (scope, password storage risk, single-operator product); no auth
  on loopback (any local process or DNS-rebinding page could reach
  tenant data).

### 10. CLI output and exit-code contract

- **Decision:** `key=value` lines (money shown formatted and as raw
  cents), Markdown for reports, stored text escaped to one line,
  exit 0 success / 1 domain-or-file error with `error: ` prefix /
  2 usage error. `--as-of` on every date-dependent command.
- **Rationale:** The CLI is both the human interface and the
  scripting interface; stable, greppable output and a small
  exit-code contract serve both. Escaping stored text prevents a
  tenant name or note from forging output lines. Deterministic
  as-of dates make support questions reproducible.
- **Rejected:** Aligned tables as the only output (fragile to parse,
  width problems with long names); JSON-only output (worse for
  humans at a terminal); tracebacks for user errors.

### 11. Demo data: fictional, fixed dates, empty-database only

- **Decision:** `demo` seeds DEMO-prefixed fictional data with fixed
  2026 dates (one lease in arrears as of 2026-04-15) and refuses to
  run if any property exists. `examples/demo-data.json` documents
  the set.
- **Rationale:** Fixed dates make documentation examples and tests
  deterministic forever; the guard makes it impossible to pollute a
  real portfolio by accident; DEMO prefixes make fictional data
  unmistakable in screenshots and exports.
- **Rejected:** Dates relative to today (examples rot, tests
  flake); merging demo data into an existing portfolio (ambiguity
  about what is real); realistic-looking invented tenants (could be
  mistaken for real people).

### 12. Documentation in English only, no invented proof

- **Decision:** All documentation, comments, and user-facing strings
  are English. Docs describe behaviour and limits only — no
  testimonials, customer counts, savings claims, or performance
  figures that were not measured.
- **Rationale:** The product is sold on trust and inspectability;
  invented proof would undermine exactly that. Behavioural claims
  in the docs are checked against the contract and the test suite
  before release.
- **Rejected:** Marketing superlatives in technical docs; quoting
  benchmark numbers from ad-hoc runs.
