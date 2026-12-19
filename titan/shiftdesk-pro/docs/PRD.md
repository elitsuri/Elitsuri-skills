# ShiftDesk Pro — Product Requirements Document

Version 1.0.0 · Status: released scope for this build

## 1. Problem

Small businesses (cafes, retail shops, clinics, small warehouses, delivery
operations, salons) schedule 3–50 hourly employees with spreadsheets,
paper rotas, or chat messages. That workflow fails in predictable ways:

- **Conflicts are discovered late.** An employee is double-booked, rostered
  during approved vacation, assigned a shift they lack the skill for, or
  pushed past their agreed weekly hours — and nobody notices until the
  schedule is published or the shift starts.
- **Building a week is manual toil.** Copying last week's grid, checking
  each person's availability by eye, and balancing hours fairly takes the
  owner-manager hours every week.
- **Cost is a surprise.** The wage bill, especially overtime past 40 hours
  a week, is only known after the fact from payroll, not while planning.
- **Changes are chaotic.** Swaps and time-off requests live in chat
  threads; the "current" schedule is whichever version someone screenshotted.
- **Existing tools are heavy.** Full workforce-management SaaS is priced
  per seat, requires accounts and onboarding, and stores the roster in a
  vendor cloud — overkill and a privacy concern for a single-location team.

ShiftDesk Pro addresses this with a local-first tool: one SQLite file, no
accounts, no dependencies, that validates every assignment against the
rules, fills a week automatically and fairly, prices it including
overtime, and explains anything it could not fill.

## 2. Target users

### Primary: owner-manager / shift planner

Runs a single-location business with hourly staff. Not necessarily
technical, but comfortable with a browser; the CLI serves the more
technical owner or their IT helper. Needs: build next week's roster in
minutes, trust that it respects availability/time-off/skills/caps, see
the cost before publishing, and handle swaps without chaos.

### Secondary: team lead / deputy

Covers planning when the owner is away. Uses the same single operator
access (web token or CLI on the shop computer). Needs the dashboard
(pending swaps/time-off, unfilled slots, projected weekly cost) to see
what needs a decision today.

### Explicitly not served in v1

- Employees self-serving via personal logins (no per-employee accounts).
- Multi-location chains, franchises, or agencies scheduling across sites.
- Payroll, tax, and compliance departments (cost is a forecast only).
- Businesses needing overnight-shift modeling or multiple time zones.

## 3. Goals

1. **A correct roster by construction.** No assignment can silently violate
   role, required skill, availability, approved time off, overlap, weekly
   cap, headcount, or duplicate rules. The only way past eligibility is an
   explicit, deliberate manager override (`--force`), and even that cannot
   break headcount, duplicate, or cancelled-shift integrity.
2. **A week in minutes.** From templates + availability to a filled,
   published week in a handful of commands or clicks, with deterministic,
   fair distribution of hours.
3. **Explainability.** Every unfilled slot reports why (per-reason counts:
   role mismatch, missing skill, not available, time off, overlap, cap),
   so the manager knows whether to hire, train, or adjust templates.
4. **Cost before commitment.** Labor-cost forecast per employee and total
   for any range, with 1.5x overtime beyond 40 h/week, exact to the cent.
5. **Local-first and private.** Data never leaves the machine unless the
   operator exports it. No account, no telemetry, no third-party code.
6. **Scriptable.** Every workflow is available from the CLI with stable
   exit codes, so backups, report generation, and imports can be cron'd.
7. **Safe by default on the network.** The web UI cannot run
   unauthenticated, binds loopback by default, and resists CSRF and
   DNS-rebinding (Host allowlist) out of the box.

## 4. Non-goals

- Payroll processing, payslips, tax, or statutory labor-law compliance
  (rest-day rules, minor-work limits, holiday premiums vary by
  jurisdiction; the 40 h / 1.5x rule is a planning default, not legal advice).
- Employee-facing apps, notifications (email/SMS/push), or calendar sync.
- Time-clock / attendance tracking and actual-vs-planned reconciliation.
- Global roster optimization (constraint solver). Greedy + manual override
  is the v1 contract; see the decision log in [MEETING.md](MEETING.md).
- Multi-tenancy, roles/permissions, audit trails, or database encryption.
- Overnight (midnight-crossing) shifts, split locations, time zones.

## 5. User stories

### Setup

- As a manager, I can add employees with role, skills, hourly rate, and a
  weekly cap, so the system knows who can do what and what they cost.
- As a manager, I can record each employee's recurring weekly availability,
  including split days, so I never roster someone outside their hours.
- As a manager, I can define recurring shift templates (weekday, times,
  role, required skill, headcount), so the standard week is described once.
- As a manager, I can import an existing roster from CSV and export it back
  out, so adopting or leaving the tool is not a lock-in event.
- As a new user, I can load fictional demo data and explore safely before
  entering real people.

### Planning a week

- As a manager, I can generate dated shifts from templates for any range,
  and re-running generation never duplicates shifts.
- As a manager, I can auto-assign the week and get a fair distribution of
  hours that respects every rule, plus a list of unfilled slots with reasons.
- As a manager, I can manually assign/unassign, confirm/decline, and — when
  I consciously accept the trade-off — force an assignment past eligibility.
- As a manager, I can publish a week's shifts once I am satisfied, and
  share the Markdown schedule report with the team through my own channel.
- As a manager, I can see coverage (filled/missing per day) and the labor
  cost of the week, including overtime, before publishing.

### Changes and requests

- As a manager, I can record time-off requests and approve/reject them;
  approving one that collides with existing assignments warns me which
  assignments to move.
- As a manager, I can process swap requests (targeted or open); approval
  re-checks that the replacement is actually eligible at that moment.
- As a manager, I can open a dashboard and immediately see headcount,
  unfilled slots in the next 7 days, pending requests, and projected
  weekly cost.

### Operations

- As an operator, I can run the whole product from one SQLite file, back it
  up by copying the file, and restore by copying it back.
- As an operator, I can serve the web UI locally with a token from the
  environment, confident it cannot start unauthenticated or be reached
  under an unapproved hostname.
- As a scripter, I can rely on exit codes (0 success, 1 expected error,
  2 usage error) and `Error: ...` messages without tracebacks.

## 6. Scope of v1

In scope, and implemented:

- Domain model: Employee, Availability, TimeOff, ShiftTemplate, Shift,
  Assignment, SwapRequest, with validated integer conventions (cents,
  minutes since midnight, ISO dates, Monday=0).
- SQLite store with parameterized SQL, foreign keys, transactions, and
  thread-safe sharing between CLI and web UI in one process.
- Scheduler service: idempotent generation, eligibility engine, greedy
  scarcity-first fair auto-assignment, manual assign/force/unassign,
  confirm/decline, swap and time-off lifecycles, labor cost with overtime,
  coverage, per-employee hours, fictional demo seed.
- CSV import/export for employees and templates with strict validation and
  formula-injection guarding.
- Markdown reports: weekly schedule, coverage, labor cost, employee hours,
  dashboard.
- Local web UI: login, dashboard, employees, schedule (generate /
  auto-assign / publish), shifts (assign/unassign), swaps, time off,
  reports; token auth, CSRF, Host allowlist, body cap, security headers.
- CLI covering every workflow; packaging (`pyproject.toml`, console
  script), Dockerfile, Makefile, CI on Python 3.11/3.12, unittest suite.

Out of scope for v1 (candidates for later, in rough priority order):
employee notifications, per-employee accounts, overnight shifts, rest-rule
checks, audit log, database encryption at rest, solver-based optimization,
calendar (ICS) export, multi-location support.

## 7. Success metrics

For a local-first tool without telemetry, success is judged by operator
outcomes and engineering quality gates rather than usage analytics:

- **Time to publish a week**: under 10 minutes for a 10-person team once
  templates and availability exist (demo dataset demonstrates the flow).
- **Zero silent rule violations**: every eligibility rule is enforced in
  the service layer and covered by tests; overrides require explicit force.
- **Explainable gaps**: 100% of unfilled auto-assign slots carry at least
  one concrete reason.
- **Cost accuracy**: labor-cost math is integer-exact and unit-tested,
  including overtime boundary (exactly 40 h), partial weeks at range
  edges, and round-half-up behavior.
- **Reliability**: full test suite green on Python 3.11 and 3.12 in CI;
  no third-party dependencies to break or audit.
- **Safety defaults verified**: web UI refuses to start without a token
  (tested), rejects disallowed Host headers and missing CSRF tokens
  (tested), CSV export neutralizes formula injection (tested).

## 8. Assumptions and constraints

- Python 3.11+ available on the operator's machine (or Docker).
- One business, one location, one local clock; shifts within a single day.
- The operator is trusted with the database file; the threat model covers
  network exposure of the web UI and hostile input files, not a malicious
  operator (see [SECURITY.md](SECURITY.md)).
- Hourly rates and caps are planning inputs supplied by the manager; the
  product does not validate them against any external source.
- All demo/example data is fictional and labelled as such.
