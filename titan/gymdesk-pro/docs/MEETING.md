# GymDesk Pro — Team Decision Log

This is the decision log of the team that built GymDesk Pro v1.0.0.
It records who was responsible for what, the decisions that shaped
the product, the rationale behind each one, and the alternatives
that were considered and rejected. It is a log of decisions and
reasoning, not a transcript; no verbatim quotes are attributed to
anyone.

## Team and responsibilities

| Role | Responsibility |
| --- | --- |
| Product lead | Scope, product requirements, the integration contract (`SPEC.md`), integration, release |
| Builder A | `domain.py`, `errors.py`, `store.py` and their tests — validated value objects and SQLite persistence |
| Builder B | `services.py`, `reports.py` and their tests — subscription/booking/check-in rules, arrears and revenue math, Markdown reports |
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
independent reviewer work only after integration, against the
contract as the reference. The established patterns of the sibling
product PropertyDesk Pro (security posture, CSV guards, web auth,
CLI style, atomic store transactions) were the reference
implementation where the contract said so.

## Review outcome and fix round

Recorded after the fact, in the order the passes actually ran:

1. **QA pass: PASS.** The integrated product passed QA with the
   full suite green at 340 tests. QA also produced low-severity
   observations that were folded into the fix round below (waitlist
   promotion ignoring member eligibility, and the revenue CLI
   printing a Python dict repr for the per-period breakdown).
2. **Independent review: NO-GO.** Despite the QA pass, the
   independent reviewer returned a no-go with three medium and
   several low findings, and the product was not released on the
   QA result alone:
   - **M1 (medium):** a `Content-Length` with more than 4300 digits
     crashed the web handler unauthenticated (Python int-parsing
     limit) instead of returning a clean error.
   - **M2 (medium):** duplicate `Content-Length`/`Host`/
     `Authorization` headers were silently first-wins.
   - **M3 (medium):** marking a booking no-show freed the seat
     without promoting the waitlist, so a newcomer could
     queue-jump; cancel-promotion also ignored whether the
     waitlisted member was still eligible.
   - **L1 (low):** failed Bearer-token attempts were not throttled
     per IP the way failed logins were.
   - **L2 (low):** dashboard/expiring/inactive raised
     `ValidationError` at boundary dates (2100-12-31, 2000-01-01,
     `within_days` 3650) from date-arithmetic bounds.
   - **L3 (low):** there was no way to archive an existing
     member/plan/trainer from the CLI or web, despite the README
     claiming archiving instead of deleting.
   - **L5 (low):** trainer overlap checks ignored spill-over
     across midnight.
   - **L9 (low):** `member_report` ignored its as-of date for
     balances and check-ins.
3. **Fix round: done.** A fixer addressed every finding above,
   plus the two QA lows, without weakening existing behaviour:
   digit-bounded `Content-Length` parsing with clean 400 +
   security headers + closed connection (checked before auth);
   duplicate singleton headers rejected (400, 403 for `Host`);
   one shared eligibility-aware waitlist promotion used by
   cancel, no-show and new bookings (earliest eligible member —
   active, with an active subscription covering the session —
   is promoted in the same transaction; ineligible members are
   skipped and stay waitlisted; newcomers cannot queue-jump an
   eligible waitlisted member); per-IP Bearer throttling matching
   login (5 failures, 60-second lockout, 429 + `Retry-After`,
   separate table); reporting windows clamped to
   2000-01-01..2100-12-31; `archive_member`/`archive_plan`/
   `archive_trainer` service methods with `member-archive`/
   `plan-archive`/`trainer-archive` CLI commands; absolute-interval
   trainer overlap across midnight; as-of-filtered member-report
   balances/check-ins (and an optional `as_of` on
   `subscription_balance`); revenue CLI per-period `key=value`
   lines. `SPEC.md`, `README.md`, `docs/USER_GUIDE.md` and
   `docs/SECURITY.md` were updated where behaviour changed.
   Regression coverage lives in `tests/test_regressions.py`
   (22 new tests). One existing test
   (`test_class_utilization_hand_checked`) asserted the old
   no-promotion-on-no-show numbers and was updated to the new,
   intended behaviour; no other existing test changed. Final
   suite after the fix round: **362 tests, all passing**
   (`PYTHONPATH=src python3 -m unittest discover -s tests`).

## Decisions

### 1. Standard library only, single SQLite file

- **Decision:** Python 3.11+ standard library only; zero third-party
  dependencies; one SQLite database file; WAL mode; foreign keys
  on; busy timeout.
- **Rationale:** The target operator is a small gym running a front-
  desk computer, not a platform team. Zero dependencies means
  install is copying a folder, there is no supply chain to patch,
  and backup is copying one file. SQLite gives real transactions,
  which the booking and overlap rules need. Member data staying on
  the operator's machine is a selling point, not a limitation.
- **Rejected:** A web framework plus ORM (dependency and upgrade
  burden for no v1 benefit); a hosted multi-tenant service (member
  data custody, recurring cost, and a far larger security surface).

### 2. Frozen contract before parallel work

- **Decision:** `SPEC.md` froze module ownership, signatures,
  bounds, and invariants before builders started; builders coded
  against signatures, not each other's code.
- **Rationale:** Four builders working in parallel need a stable
  seam. Ambiguities are resolved in the contract, where every
  builder sees the answer, instead of in one builder's files.
- **Rejected:** Letting each builder design their layer and
  reconciling at integration (integration becomes a rewrite);
  sequential single-builder development (slower, and loses the
  independent-test benefit of separate ownership).

### 3. Atomic check-then-write transactions

- **Decision:** Every service check-then-write sequence
  (subscription creation, freeze/unfreeze, booking plus waitlist
  promotion, check-in, demo seed, CSV/web create-plus-status) runs
  in one re-entrant `BEGIN IMMEDIATE` store transaction.
- **Rationale:** A gym has more than one terminal. Without atomicity,
  two desks can both take the last seat in a class, both start
  overlapping subscriptions, or both check a member in. The
  PropertyDesk Pro review showed this exact failure mode; the
  pattern was adopted up front here rather than rediscovered.
- **Rejected:** Relying on unique constraints alone (the booking rule
  cannot be a plain unique constraint because cancelled rows repeat);
  application-level locks (do not span processes).

### 4. Full price due at subscription start; no installments in v1

- **Decision:** The full subscription price is due at `start_on`.
  Partial payments reduce arrears; overpayment is credit. There is
  no installment schedule in v1.
- **Rationale:** It keeps arrears math unambiguous and auditable —
  price snapshot minus payments — and matches how many small gyms
  actually sell term memberships. An installment engine (schedules,
  due dates, late rules) is a product of its own.
- **Rejected:** Monthly proration of term plans (invents due dates
  the operator never agreed with the member); blocking partial
  payments (front desks take part-payments in practice).

### 5. Price snapshot and computed end date

- **Decision:** Starting a subscription copies the plan price and
  sets `end_on = start_on + duration_days - 1`. Later plan edits
  never change existing subscriptions.
- **Rationale:** Members bought a specific deal; arrears and revenue
  must reflect what was sold, not today's price list.
- **Rejected:** Joining to the live plan price at report time
  (history changes when prices change); operator-entered end dates
  (inconsistent terms, easy off-by-one errors).

### 6. Freeze extends the end date, with caps and overlap re-check

- **Decision:** Freezing (1–90 days at a time, 180 days total) moves
  `end_on` out by the freeze length; the extension is re-checked
  against the member's other active/frozen subscriptions and fails
  atomically on overlap. Frozen subscriptions do not auto-expire.
- **Rationale:** Members freeze for travel or injury and expect the
  paid days back. Caps stop a freeze from becoming an indefinite
  hold, and the re-check stops a freeze from silently overlapping a
  renewal the member already bought.
- **Rejected:** Freeze as a pure status flag with no date change
  (member loses paid days); unlimited freeze (subscriptions never
  end, arrears and capacity planning rot).

### 7. Waitlist promotion inside the cancel transaction

- **Decision:** Booking a full class waitlists; cancelling a booked
  seat promotes the earliest waitlisted booking (by id) in the same
  transaction. Booking requires an active subscription covering the
  session date. *(Amended in the fix round after the independent
  review's M3: a no-show promotes too, promotion re-checks
  eligibility and skips ineligible members, and a newcomer cannot
  queue-jump an eligible waitlisted member.)*
- **Rationale:** First-come-first-served is the rule members expect,
  and doing it atomically means a seat is never both free and
  promised. The subscription gate stops lapsed members taking seats
  from paying ones.
- **Rejected:** Manual promotion from a list (seats sit empty,
  favoritism disputes); promoting on next booking attempt (a
  newcomer could jump the queue).

### 8. Check-in gating: covering subscription, one per day, plan cap

- **Decision:** Check-in requires an active member with an active
  subscription covering the day; one check-in per member per day
  (also a database unique constraint); plan `max_checkins` (0 =
  unlimited) caps check-ins inside the subscription term.
- **Rationale:** Check-ins are both the door-control record and the
  raw material for the inactive-member retention list; they must be
  trustworthy. The cap supports punch-card style plans without a
  separate product type.
- **Rejected:** Allowing check-in on frozen/expired subscriptions
  with a warning (warnings at a busy door become policy); counting
  caps per calendar month (term-based counting matches what was
  sold).

### 9. Trainer overlap protection, member booking uniqueness in service

- **Decision:** A trainer cannot have overlapping sessions
  *(amended in the fix round, finding L5: overlap is judged on
  absolute intervals, including spill-over past midnight)*. One
  non-cancelled booking per member per session is
  enforced by the service, not a SQL unique constraint, because
  cancelled booking rows may legitimately repeat.
- **Rationale:** Both rules are "check then write" and belong inside
  the atomic transaction; only one of them can also be a constraint.
- **Rejected:** Deleting cancelled bookings to make a unique
  constraint possible (destroys history and attendance audit).

### 10. Money, dates, and text are strict at every front door

- **Decision:** Integer cents bounded to `0..10**12`, positive where
  required; real calendar dates, years 2000–2100; validated
  `HH:MM` times; stripped, length-bounded text with control
  characters and lone surrogates rejected; booleans are not ints.
  CLI, web, and CSV share the domain validators.
- **Rationale:** Three input paths that validate differently drift
  into three different products, and the laxest one becomes the
  attack surface. Clean rejection beats an encoding crash or a
  silently coerced float.
- **Rejected:** Float money with rounding at display (rounding drift
  in arrears); per-layer validation (drift); accepting free-form
  dates (ambiguous ordering breaks every range query).

### 11. CSV scope and duplicate-payment guard

- **Decision:** CSV covers members, plans, trainers, and payments
  only. File ids are ignored on import except
  `payments.subscription_id`. An exact-duplicate payment row is a
  row error. Export guards spreadsheet formula injection and import
  reverses the guard exactly.
- **Rationale:** Those four entities are the migration path from a
  spreadsheet; subscriptions, sessions, and bookings carry rules
  that a flat file cannot express safely. The duplicate guard makes
  re-import idempotent for money, which is where a silent double
  hurts most.
- **Rejected:** Full-database CSV round-trip (false promise of a
  backup format); importing payments without duplicate detection
  (re-running an import doubles revenue).

### 12. Web token from the environment only, fail closed

- **Decision:** The web token comes from `GYMDESK_TOKEN` (or a
  `--token-env` variable), never a CLI value or URL. Loopback
  without a token generates one and prints it once to stderr;
  non-loopback without a token refuses to start. Login uses an
  HttpOnly SameSite=Strict session cookie; cookie POSTs need CSRF;
  Host allowlist, security headers, body/timeout/connection bounds
  follow the PropertyDesk Pro posture.
- **Rationale:** The web UI is the only network surface and it holds
  member data. Failing closed on network binds prevents the classic
  "demo token on a public port" accident, and environment-only
  tokens stay out of shell history and process listings.
- **Rejected:** A `--token` flag (leaks via `ps` and history);
  username/password accounts (a bigger identity system than a
  single-operator tool needs in v1); no-auth localhost mode
  (DNS rebinding makes "localhost only" weaker than it looks).

### 13. CLI output is greppable and cannot be forged by stored text

- **Decision:** One `key=value` line per record; `_cents` values
  shown formatted and raw; stored text escaped to one line; domain
  errors are `error: ...` on stderr with exit 1, usage errors exit
  2, success exit 0; option abbreviations are disabled so `--token`
  can never be misread as `--token-env`.
- **Rationale:** Front-desk scripts and operators both read this
  output. One-line escaping stops a crafted member name from
  forging log lines, and stable exit codes make the CLI composable.
- **Rejected:** Pretty tables (fragile to parse, break on long
  names); JSON-only output (hostile to a human at a terminal).

### 14. Demo data is fictional, labelled, and guarded

- **Decision:** `seed_demo` creates deterministic `DEMO`-prefixed
  data with fixed 2026 dates — including an arrears case, an
  expiring subscription, a frozen subscription, and a full class
  with a waitlist — and refuses to run if members already exist.
- **Rationale:** Evaluation needs data that exercises the
  interesting paths, and the guard makes it impossible to seed demo
  members into a real gym database by accident.
- **Rejected:** Realistic-looking invented names (could be mistaken
  for real members); seeding into a non-empty database with a
  warning (warnings get clicked through).
