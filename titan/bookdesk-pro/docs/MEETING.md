# BookDesk Pro — Team Decision Log

This is the decision log of the team that built BookDesk Pro v1.0.0.
It records who was responsible for what, the decisions that shaped the
product, the rationale behind each one, and the alternatives that were
considered and rejected. It is a log of decisions and reasoning, not a
transcript; no verbatim quotes are attributed to anyone.

## Team and responsibilities

| Role | Responsibility |
| --- | --- |
| Product lead | Scope, product requirements, the integration contract (`SPEC.md`), integration of the builders' work, release |
| Builder A | `domain.py`, `errors.py`, `store.py` and their tests — validated value objects and SQLite persistence |
| Builder B | `services.py`, `reports.py` and their tests — booking rules, waitlist promotion, ledger/balances, Markdown reports |
| Builder C | `io_csv.py`, `web.py` and their tests — CSV interchange and the token-authenticated web UI |
| Builder D | `cli.py`, packaging (`pyproject.toml`, `Dockerfile`, `Makefile`, CI), documentation, and CLI tests |
| QA | Independent test pass over the integrated product |
| Independent reviewer | Pre-release gate: contract compliance, security requirements, documentation accuracy |
| Fixer | Addressing QA/reviewer findings before release |

Working method: the product lead froze the contract in `SPEC.md`
(module boundaries, signatures, bounds, invariants) before parallel
work started, so builders could code against signatures rather than
each other's implementations. Each builder owned their files
exclusively; cross-boundary needs were resolved by clarifying the
contract, not by editing another builder's files. QA and the reviewer
worked only after integration, against the contract as the reference.

## Decisions

### 1. Standard library only, single SQLite file

- **Decision:** Python 3.11+ standard library only; zero third-party
  dependencies; one SQLite database file; WAL mode; foreign keys on.
- **Rationale:** The target operator runs a shop computer, not a
  platform team. Zero dependencies means install is copying a folder,
  there is no supply chain to patch, and backup/restore is copying one
  file. SQLite gives real transactions, which the booking rules need.
- **Rejected:** A web framework + ORM (install/upgrade burden,
  dependency risk, no benefit at this scale); a hosted multi-tenant
  service (accounts, subscriptions, and customer data leaving the
  premises — the opposite of the product's local-first promise);
  JSON-file storage (no atomic check-then-book, corruption risk).

### 2. Integer cents for all money

- **Decision:** Every money value is an integer number of cents,
  bounded `0..100_000_000`; ledger amounts `1..100_000_000`. Floats
  never carry money. CLI flags are `--*-cents`; display formatting to
  a decimal happens only at the edge, with no assumed currency symbol.
- **Rationale:** Balances must be exact and auditable. Integer cents
  make arithmetic trivially correct and testable, and the bound keeps
  absurd values out. Currency neutrality keeps the product usable
  anywhere without configuration.
- **Rejected:** Float amounts (rounding drift in balances — the exact
  failure the product exists to prevent); `Decimal` end-to-end
  (correct but heavier at every boundary: SQL, CSV, CLI parsing);
  storing a currency per business in v1 (scope without a user need).

### 3. Buffers consume working hours

- **Decision:** A booking is feasible only if
  `start + duration + buffer <= closing`, and a candidate's occupied
  interval `[start, end + buffer)` must not overlap blocks or other
  bookings' occupied intervals. Cleanup time is bookable-time, not
  free time.
- **Rationale:** The buffer exists because the resource is genuinely
  unavailable during cleanup. Allowing a booking whose buffer runs
  past closing, or a follow-up that starts during cleanup, recreates
  the double-booking problem the product promises to solve. One
  feasibility definition shared by slot search and booking keeps the
  two from disagreeing.
- **Rejected:** Buffer as display-only padding (slots would lie);
  buffer allowed past closing (staff stay late by design);
  buffer only *between* bookings (first/last bookings of the day
  would behave inconsistently).

### 4. Waitlist auto-backfill, FIFO

- **Decision:** Cancelling a booking automatically promotes the
  earliest-created waiting entry for the same date and service whose
  resource matches (or is "any") and whose window contains a feasible
  start at or after the freed start. Promotion happens in the same
  transaction as the cancellation; the operator is told who was
  promoted. A promotion conflict leaves the entry waiting and does not
  fail the cancellation.
- **Rationale:** A freed slot loses value by the minute; requiring a
  human to work a list means the chair stays empty. FIFO is the only
  ordering customers perceive as fair, and creation order is already
  recorded. Doing it transactionally means the slot can never be both
  promoted and manually booked.
- **Rejected:** Notify-and-wait "offer" flow with expiry timers in v1
  (needs a notification channel the product deliberately does not
  have; the `offered` status exists in the model for a future
  version); best-fit ordering (skipping the queue reads as favouritism
  and is harder to explain); promoting only exact-start matches (most
  freed slots would go unfilled).

### 5. Append-only deposit / no-show ledger

- **Decision:** Money movement is append-only ledger entries
  (`deposit_paid`, `deposit_refunded`, `no_show_fee`, `payment`,
  `refund`). Balance is computed from completed bookings, no-show
  fees, and ledger entries — never stored. Marking a no-show charges
  its fee (default: the booking deposit) in the same transaction as
  the status change. Price/deposit are snapshotted onto the booking.
- **Rationale:** An append-only ledger is auditable: every cent of a
  balance can be traced to an entry, and corrections are new entries
  rather than edits. Computing the balance removes a whole class of
  drift bugs. Snapshotting means price changes never rewrite what a
  customer was quoted.
- **Rejected:** A stored balance column updated in place (drift,
  unauditable); editing/deleting ledger entries (destroys the audit
  trail); charging no-show fees as a separate manual step (it would
  be forgotten, which is the status quo the product replaces);
  counting confirmed future bookings in the balance (customers would
  appear to owe money for appointments that have not happened).

### 6. Token + CSRF web UI, loopback-first

- **Decision:** The web UI requires a token (minimum 16 chars) read
  only from the `BOOKDESK_TOKEN` environment variable; the server
  refuses to start without one. Auth via Bearer header or login form
  with HttpOnly SameSite=Strict session cookie, constant-time
  comparison, session rotation on login, CSRF token on every POST,
  Host-header allowlist (loopback by default, `--allowed-host` to
  extend), 256 KiB body cap, restrictive security headers, no token in
  URLs or logs, no unauthenticated health endpoint.
- **Rationale:** The UI holds customer contact details and can cancel
  real appointments. The realistic attackers are other devices on the
  local network, malicious websites in the operator's browser (CSRF,
  DNS rebinding), and token leakage through shell history/process
  listings/URLs. Each control maps to one of those. Loopback-first
  with explicit opt-in hostnames keeps the safe configuration the
  default, including in Docker where binding `0.0.0.0` must not widen
  trust.
- **Rejected:** No auth "because it is local" (local networks are not
  trusted, and rebinding makes "local" reachable from the web);
  username/password accounts in v1 (password storage and recovery
  burden for a single-operator tool); token as a CLI flag or URL
  parameter (leaks into history, `ps`, logs, and referers);
  permissive CORS/Host handling for convenience (removes the
  rebinding defence).

### 7. English-only documentation and strings

- **Decision:** All documentation, code comments, CLI output, and web
  UI strings are in English only.
- **Rationale:** One language across contract, code, tests, and docs
  removes translation drift between what the contract says and what
  the product prints, and keeps the codebase reviewable by the widest
  set of contributors. Error messages can then be asserted verbatim in
  tests.
- **Rejected:** Mixed-language docs (drift, unreviewable corners);
  an i18n framework in v1 (scope; the string surface is small enough
  to internationalise later if a real need appears).

### 8. Fictional, labelled demo data

- **Decision:** `seed-demo` and `examples/demo-data.json` contain only
  fictional records, labelled `(fictional)` / "Demo", with
  `example.invalid` emails. Seeding is idempotent. No real personal
  data appears anywhere in the repository, tests, or docs.
- **Rationale:** Operators need realistic data to evaluate the product,
  and tests need stable fixtures — neither justifies real personal
  data in a codebase. Labelling prevents demo records from being
  mistaken for real customers if a demo database is kept, and
  idempotency makes the demo safe to re-run.
- **Rejected:** Unlabelled realistic seed data (indistinguishable from
  real records); no demo data (every evaluator starts from an empty
  book and cannot see waitlist/ledger behaviour); anonymised real
  data (still personal data, still a liability).

### 9. Strict validation, clean errors

- **Decision:** Every public function validates types strictly
  (`bool` is not an `int`; strings are never coerced to numbers);
  domain objects validate on construction; SQLite CHECK constraints
  mirror the rules; the CLI parses strict `HH:MM` / `YYYY-MM-DD` /
  integer cents and reports user errors as one `Error: ...` line with
  exit code 2 and no traceback.
- **Rationale:** Adapters are where bad input enters. Failing loudly
  at the boundary, with a message an operator can act on, beats
  silently rounding `49.99` to `49` cents or accepting `9:00` in one
  place and rejecting it in another. Mirroring rules in the database
  protects against hand-edited data.
- **Rejected:** Lenient parsing/coercion (silent data corruption);
  tracebacks for user error (unusable for operators, leaks internals);
  validation only in adapters (the store could still be handed
  nonsense by the next adapter).

### 10. Contract-first parallel build

- **Decision:** The product lead froze module boundaries and
  signatures in `SPEC.md` before implementation; builders owned
  disjoint files and coded against the contract; QA and an
  independent reviewer gated the integrated result; a fixer addressed
  findings.
- **Rationale:** Four builders in parallel need a stable interface
  more than they need flexibility. A written contract also becomes the
  test oracle for QA/review: behaviour is checked against the spec,
  not against whoever wrote the code.
- **Rejected:** Sequential single-builder development (slower, no
  independent review); parallel work without a contract (integration
  churn at every boundary); reviewing against the implementation
  itself (tests that merely restate the code prove nothing).

## Open questions deferred past v1

- Offer-and-expire waitlist flow once a notification channel exists.
- Per-user accounts/roles if multi-operator businesses adopt the tool.
- Recurring appointments and multi-resource bookings (e.g. staff +
  room together).
- Deactivate/reactivate controls in the CLI/web UI (present in the
  store/service layer; not exposed in v1 adapters).
- Internationalisation of UI strings, if demand appears.
