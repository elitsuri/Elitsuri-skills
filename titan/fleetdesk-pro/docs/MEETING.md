# FleetDesk Pro — Team Decision Log

This is the decision log of the team that built FleetDesk Pro v1.0.0.
It records who was responsible for what, the decisions that shaped the
product, the rationale behind each one, and the alternatives that were
considered and rejected. It is a log of decisions and reasoning, not a
transcript; no verbatim quotes are attributed to anyone.

## Team and responsibilities

| Role | Responsibility |
| --- | --- |
| Product lead | Scope, product requirements, the integration contract (`SPEC.md`), integration, release |
| Builder A | `domain.py`, `errors.py`, `store.py` and their tests — validated value objects and SQLite persistence |
| Builder B | `services.py`, `reports.py` and their tests — assignment rules, due detection, fuel/cost math, Markdown reports |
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
contract, not by editing another builder's files. QA and the reviewer
worked only after integration, against the contract as the reference.

## Decisions

### 1. Standard library only, single SQLite file

- **Decision:** Python 3.11+ standard library only; zero third-party
  dependencies; one SQLite database file; WAL mode; foreign keys on.
- **Rationale:** The target operator runs a small fleet from a shop
  computer, not a platform team. Zero dependencies means install is
  copying a folder, there is no supply chain to patch, and backup is
  copying one file. SQLite gives real transactions, which the
  assignment-overlap and odometer rules need.
- **Rejected:** A web framework + ORM (install/upgrade burden,
  dependency risk); a hosted telematics service (accounts,
  subscriptions, location data leaving the premises — the opposite of
  the product's local-first promise); JSON-file storage (no atomic
  check-then-assign).

### 2. Integer units for money, fuel, and distance

- **Decision:** Money is integer cents, fuel volume integer
  millilitres, distance integer kilometres, all bounded. Floats never
  carry money or volume; display formatting happens only at the edge,
  with no assumed currency symbol.
- **Rationale:** Cost-per-kilometre is the number the product exists
  to make trustworthy. Integer arithmetic keeps it exact, auditable,
  and testable; bounds keep absurd values out.
- **Rejected:** Float amounts (rounding drift); `Decimal` end-to-end
  (heavier at every boundary: SQL, CSV, CLI); litres as a float
  (0.1-litre pump readings would accumulate error).

### 3. The odometer never goes backwards

- **Decision:** Every record carrying an odometer reading (assignment
  start/end, maintenance, fuel) must be at or above the vehicle's
  current odometer, and advances it inside the same transaction.
  A lower reading raises `StateError`.
- **Rationale:** A decreasing odometer silently corrupts fuel
  efficiency, maintenance due dates, and cost-per-kilometre — exactly
  the outputs a fleet operator acts on. Rejecting the record forces
  the typo to be fixed at entry time.
- **Rejected:** Accept-and-warn (warnings get ignored, reports stay
  wrong); per-record-type odometers (three sources of truth);
  allowing backdated corrections without a rule (an explicit
  correction flow is future work, not a silent hole).

### 4. Assignment overlap is inclusive and two-sided

- **Decision:** An assignment conflicts with any existing assignment
  of the same vehicle **or** the same driver whose date interval
  intersects, with intervals treated as inclusive (sharing one
  boundary day conflicts) and open-ended assignments extending to
  infinity.
- **Rationale:** A vehicle cannot be driven by two people on the same
  day, and a driver cannot drive two vehicles on the same day, in
  the day-granularity model this product uses. Inclusive boundaries
  match how operators think about "assigned until Friday".
- **Rejected:** Half-open intervals (boundary-day double-booking);
  vehicle-only checks (driver double-booked); time-of-day granularity
  (scope without a user need in v1).

### 5. Maintenance due on distance and/or time, whichever bites first

- **Decision:** A plan carries an interval in kilometres and/or days.
  Due status is overdue when either dimension passes its due point,
  due-soon within 500 km or 14 days, and unknown only when neither
  dimension has a baseline. Recording maintenance against a plan
  advances its baseline, never backwards.
- **Rationale:** Real service schedules are "every 10,000 km or 12
  months". Modelling only one dimension misses the other failure
  mode (low-use vehicles ageing out, high-use vehicles wearing out).
- **Rejected:** Date-only reminders (the common spreadsheet failure);
  auto-creating the next plan instance on completion (baseline
  advance is simpler and keeps one row per recurring job).

### 6. Fuel efficiency by the full-tank method

- **Decision:** Consumption is computed only between full tanks: the
  volume of all fills after the first full tank up to and including
  the last full tank, over the odometer distance between them.
  With fewer than two full tanks the result is explicitly unknown.
- **Rationale:** Partial fills make per-fill consumption meaningless;
  the full-tank method is the standard honest calculation and needs
  no assumptions about tank level.
- **Rejected:** Per-fill litres/100km (noise presented as data);
  estimating tank level (invented precision).

### 7. Local web UI with token auth, no accounts

- **Decision:** The optional web UI binds loopback by default,
  requires a bearer token or a login cookie, enforces CSRF on cookie
  POSTs, an allowlist on the Host header, strict JSON types, and
  security headers. The token is never accepted in a URL and never
  logged.
- **Rationale:** The operator may want a dashboard on the shop
  computer or LAN, but fleet data (plates, drivers, costs) must not
  become an unauthenticated LAN service by accident.
- **Rejected:** No auth on loopback (DNS-rebinding and other local
  processes); user accounts/passwords (scope, credential storage);
  token in query string (leaks into logs and history).

### 8. CSV as the interchange format, guarded both ways

- **Decision:** Vehicles, drivers, fuel, and maintenance export and
  import as CSV with exact headers, spreadsheet formula-injection
  guarding on export, exact round-trip on import, bounded size/rows,
  and row-level error reporting. Import goes through the service
  layer so every business rule still applies.
- **Rationale:** Small operators live in spreadsheets; CSV is how
  data gets in and out. Unguarded export turns a plate or note into a
  spreadsheet formula on someone else's machine.
- **Rejected:** A proprietary backup format (lock-in); importing
  directly into tables (bypasses odometer and uniqueness rules);
  all-or-nothing import (one bad row blocks a thousand good ones).

## Scope boundaries for v1

No GPS/telematics, no route planning, no driver app, no multi-user
accounts, no cloud sync, no automatic reminders by email/SMS (reports
only — the operator decides who gets contacted), and no currency
conversion. Each was considered and left out deliberately: v1 is the
local record-keeping and due/cost reporting core, done correctly.
