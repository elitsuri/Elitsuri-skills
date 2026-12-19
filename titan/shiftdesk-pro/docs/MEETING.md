# ShiftDesk Pro — Team Meeting Record and Decision Log

Date: 2026-12-19
Project: ShiftDesk Pro v1.0.0 (TITAN Software Labs)
Format: working session of the agent team building this product. This is
an honest decision log of that team: participants are listed by role,
decisions record the options considered and the rationale, and open risks
are stated plainly. No human names are invented; no outcome is claimed
that the code and tests do not back up.

## Participants (by role)

- **Product lead** — scope, contract between builders, integration,
  release criteria.
- **Builder A — domain and store** — validated dataclasses, SQLite schema,
  transactions.
- **Builder B — services and reports** — scheduler rules, auto-assignment,
  swaps/time-off, labor cost, Markdown reports, demo seed.
- **Builder C — CSV and web** — import/export safety, local web UI,
  authentication and browser-facing hardening.
- **Builder D — CLI, packaging, and docs** — command-line interface,
  project packaging, user/developer documentation.
- **QA** — independent test pass over the integrated product.
- **Independent reviewer** — code review gate before release; findings
  must be resolved or explicitly accepted before pushing.

## Agenda

1. Confirm product scope for v1 (what a small-business scheduler must do,
   and what it must refuse to pretend to do).
2. Freeze the inter-module contract so four builders can work in parallel.
3. Decide core representations: money, time, dates, skills.
4. Decide the auto-assignment algorithm and its fairness/explainability
   contract.
5. Decide overtime and labor-cost rules.
6. Decide web authentication and network-exposure defaults.
7. Decide interchange formats and hostile-input handling.
8. Agree quality gates: tests, independent review, release criteria.
9. Record open risks and deferred work.

## Decisions

### D1. Standard library only, SQLite, single file

**Decision:** Python 3.11+ standard library only; no third-party runtime
or test dependencies; one SQLite database file per business.

**Rationale:** The target operator is a small business without IT staff.
Zero dependencies means zero install friction, zero supply-chain surface,
and a product that still runs in five years. SQLite gives real
transactions, constraints, and concurrent-reader behavior in a file the
operator can copy to back up. The cost — hand-rolled web layer, no ORM,
no migration framework — is acceptable at this scale and is contained in
`store.py` and `web.py`.

**Alternatives rejected:** a web framework + ORM (install and upgrade
burden, dependency risk); a hosted multi-tenant service (accounts,
privacy, operating cost — contrary to the local-first brief).

### D2. Integer cents, minutes since midnight, ISO dates, Monday weeks

**Decision:** Money is integer cents; times of day are minutes since
midnight (0..1440); dates are ISO `YYYY-MM-DD` strings; weekdays are
Monday=0..Sunday=6; weeks start Monday. Shifts never cross midnight.

**Rationale:** Floats have no place in pay math; integers make cost
calculations exact and auditable to the cent. Minutes-since-midnight makes
overlap and coverage checks simple integer comparisons. ISO date strings
sort lexicographically, so range queries and week bucketing are trivial
and timezone-free. Monday-start weeks match how most small businesses
plan rotas and how the overtime rule is defined. Same-day shifts keep
availability/overlap logic comprehensible; overnight work is modeled as
two shifts, and the limitation is documented rather than hidden.

**Consequence:** every layer shares these conventions; the CLI is the only
place `HH:MM` text exists, and it parses strictly (zero-padded, 24-hour,
`24:00` only as an end time).

### D3. One required skill per template; exact role matching

**Decision:** An employee has a role plus a set of skills; a template/shift
requires one role and at most one skill. Matching is exact (CLI normalizes
case on entry; CSV preserves case and must be consistent).

**Rationale:** It mirrors how small teams actually staff ("needs a
cashier who can run the till") and keeps eligibility explainable in one
sentence. Multi-skill requirements and role hierarchies were deferred:
they complicate the unfilled-reason reporting that managers rely on.

### D4. Greedy fair auto-assignment, not a constraint solver

**Decision:** Auto-assignment is greedy: shifts ordered by date/start with
scarcest-first tie-breaking among simultaneous shifts; candidates scored
by fewest minutes assigned that week, then lower hourly rate, then id.
Every eligibility rule is a hard constraint. Unfilled slots return
per-reason counts.

**Rationale:** A solver (ILP/CP) would need a third-party dependency
(violating D1) or a large hand-rolled search, would be harder to make
deterministic and explainable, and solves a problem — global optimality —
that small teams rarely have: they need a fair, legal roster plus a clear
list of gaps and why. Scarcity-first ordering captures most of the
practical benefit (hard shifts pick first) with an algorithm a manager can
reason about. Determinism (id tie-break) makes results reproducible and
testable. Manual assign/swap with explicit `--force` is the escape hatch
when local knowledge beats the heuristic.

**Accepted trade-off:** greedy can occasionally leave a slot unfilled that
reshuffling would fill. The unfilled-reasons report makes that visible
instead of silent, which the team judged more valuable than optimality.

### D5. Eligibility is hard; force is explicit and bounded

**Decision:** Seven eligibility checks (active, role, skill, covering
availability window, approved time off, overlap, weekly cap) block
assignment. `--force` skips exactly those, and never headcount,
duplicate-assignment, or cancelled-shift integrity, which are also
enforced by database constraints.

**Rationale:** The product's core promise is "no silent rule violations."
A manager override must exist for real life (someone volunteers on a day
off), but it must be a deliberate, visible act — and it must not be able
to corrupt structural integrity.

### D6. Overtime: 1.5x beyond 40 h per Monday-start week, integer-exact

**Decision:** Labor cost splits each employee-week at 2400 minutes;
overtime minutes price at 1.5x. Cost is computed with integer arithmetic,
rounded half-up once per employee-week. Ranges clip weeks (only minutes
inside the range count). The employee's personal weekly cap is a separate
eligibility rule and does not change overtime pricing; a cap of 0 means
"no cap."

**Rationale:** 40 h / 1.5x is the most widely recognized overtime rule and
a sane planning default; the docs state clearly that it is a forecast,
not payroll or legal advice. Integer math with a single defined rounding
point makes figures reproducible and testable at the boundary (exactly
40 h = no overtime). Clipping is the least surprising behavior for
arbitrary report ranges, and is documented with guidance to query whole
weeks for payroll-style numbers.

### D7. Token authentication, environment-only, loopback by default

**Decision:** The web UI refuses to start without a non-empty token. The
CLI reads it only from `SHIFT_DESK_TOKEN` — never a CLI argument, never a
URL. Bearer header or login-session cookie (`HttpOnly`, `SameSite=Strict`,
rotated on login); constant-time comparison. Default bind is loopback;
a `Host` allowlist (loopback names plus explicit `--allowed-host`) is
enforced regardless of bind address. CSRF tokens (HMAC of session, keyed
by the auth token) on every POST including login. Body cap, GET/POST
only, HTML escaping, restrictive headers.

**Rationale:** Lessons from local-tool security failures generally: tools
that *can* run unauthenticated eventually *do*; tokens in argv leak into
history and process listings; tokens in URLs leak into logs; and a
loopback service is still reachable by malicious websites via CSRF and
DNS rebinding unless Host and CSRF are checked. Each default was chosen
so the safe configuration is the zero-configuration one, and widening
exposure is an explicit, documented act. The team explicitly accepted
the limits: one shared operator token, no rate limiting, plain HTTP —
mitigated by loopback default and reverse-proxy guidance, and stated in
SECURITY.md rather than papered over.

### D8. CSV interchange with hostile-input handling

**Decision:** Employees/templates CSV with exact headers, row-level error
reporting, size/integer bounds, and spreadsheet formula-injection guarding
on export (with round-trip unguarding on import). Import is additive;
ids are never reused; partial success exits non-zero in the CLI.

**Rationale:** CSV is how small businesses move rosters between tools, and
also a classic injection vector (a name starting with `=` becoming a
spreadsheet formula). Strictness with per-row errors beats silent coercion:
the operator learns exactly which rows failed and why.

### D9. Lifecycles are small state machines with final terminal states

**Decision:** Time off `pending -> approved|rejected`; swaps
`pending -> approved|rejected|cancelled`; assignments
`assigned -> confirmed|declined` (declined is final). Re-applying the same
terminal transition is idempotent; crossing to a different one conflicts.
Swap approval revalidates eligibility at approval time and moves the
assignment atomically. Time-off approval never deletes existing
assignments; it reports conflicts for the manager to resolve.

**Rationale:** Predictable lifecycles prevent the "which version is
current?" chaos the product exists to remove. Revalidation at approval
time closes the race where a swap target becomes ineligible between
request and approval. Reporting rather than auto-deleting conflicts keeps
the manager in control of people decisions.

### D10. Documentation and demo data are part of the product

**Decision:** README, PRD, SPEC, ARCHITECTURE, SECURITY, USER_GUIDE, this
decision log, and a release report ship with the code, in English. Demo
data is fictional, labelled ("Demo" names), idempotent to seed, and
documented as an example dataset. No personal data appears anywhere in
the product, tests, or docs.

**Rationale:** A scheduling tool holds sensitive business data; operators
deserve to know exactly what it does, what it does not protect, and how
to back it up — before trusting it with a real roster.

## Quality gates agreed

- Every builder ships tests for their layer; CLI tests drive `main()`
  end-to-end against temporary databases, including clean-error behavior
  (exit 1, no traceback) and serve-without-token refusal.
- Full suite green on Python 3.11 and 3.12 in CI; byte-compilation clean.
- Independent review of the integrated code before release; security
  defaults (token, Host, CSRF, CSV guard) verified by tests, not just
  by reading code.
- Docs must match behavior: CLI reference, CSV formats, and rules in
  SPEC.md are checked against the implementation during review.
- Release only after QA and independent review pass; the release report
  records test counts and the commit.

## Open risks and deferred work

- **Greedy optimality gap** (D4): accepted; revisit only if real rosters
  show frequent avoidable gaps. A solver would break D1 unless hand-rolled.
- **No availability removal/editing UI or CLI command** beyond additive
  windows: known usability gap; the store replaces sets atomically, so a
  future command is straightforward.
- **Single shared token, no audit log, no rate limiting, plain HTTP**
  (D7): accepted for local-first v1 with documented mitigations; the
  first things to add if network exposure becomes a primary use case.
- **Database unencrypted at rest:** accepted; operator guidance covers
  permissions, disk encryption, and encrypted backups.
- **No overnight shifts, rest-period rules, notifications, per-employee
  accounts, or multi-location:** deferred by scope (PRD §4/§6), with
  extension seams noted in ARCHITECTURE.md §10.
- **Schema migrations:** v1 has no migration framework; the first schema
  change must add `PRAGMA user_version` handling so existing databases
  keep opening.
- **CSV covers employees/templates only:** availability must be re-entered
  after a CSV migration; documented in the user guide.

## Action items

- Builder A: domain + store + tests. Builder B: services + reports +
  demo seed + tests. Builder C: CSV + web + security tests. Builder D:
  CLI + packaging + docs + CLI tests. (Parallel, against the frozen
  contract.)
- Product lead: integrate, run full suite, coordinate QA and independent
  review, finalize REPORT.md with verified test counts and commit, push.
- All: any contract change during the build is raised to the product lead
  immediately rather than silently diverging — parallel builders depend
  on it.
