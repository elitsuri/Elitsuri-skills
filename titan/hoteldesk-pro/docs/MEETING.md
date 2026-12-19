# HotelDesk Pro — Team Meeting Transcript

Build kickoff and design-decision session for HotelDesk Pro 1.0.0.
Attendees by role: **Lead** (product/architecture), **Core** (domain +
store), **Services** (business logic), **Reports/CSV** (reporting and
import/export), **CLI/Web** (interfaces), **Docs** (documentation and
packaging). This transcript records the decisions the build follows;
the binding interface contract is `docs/SPEC.md`.

---

**Lead:** Goal for this build: a serious, sellable property-management
tool for small hotels and guesthouses — not a toy. Local-first, one
SQLite file, Python standard library only, CLI plus a local web
dashboard. Six builders, one contract: the SPEC. If your module needs
something another module owns, it goes in the SPEC, not in a side
channel. First decision: money.

**Core:** Integer cents everywhere, no exceptions. Rates, charges,
payments, totals, balances — all `int` cents in the database and in
every function signature. Floats for money are how a folio ends up a
cent short at checkout and the guest argues at the desk. Input is a
decimal string, parsed strictly: strings only, max two decimals, no
separators, reject bool and float outright, cap at `MAX_CENTS`.
Percentages — tax, the cancellation tier — in basis points, round
half up, deterministic.

**Services:** Agreed. That also means quote math is trivially
auditable: per-night rate cents, sum, tax on the room total, grand
total. No rounding modes to argue about.

**Lead:** Dates and nights.

**Core:** ISO `YYYY-MM-DD` strings, strict validation, real calendar
dates, years 2000–2100. Stays are half-open: `[check_in, check_out)`.
Check-out morning frees the room for that night's guest. Overlap,
nights-between, and the per-night date list are pure functions in
`domain.py` — one convention used by booking, availability, and
occupancy alike.

**Reports/CSV:** Half-open makes occupancy clean too: a reservation
covers night D if `check_in <= D < check_out`. Rooms sold per day,
occupancy, ADR, RevPAR all fall out of that. Revenue per night is
recomputed through the same nightly-rate function the quote uses, so
reports and bookings can never price a night differently.

**Lead:** Cancellation policy. This is the rule guests will quote back
at the property, so it has to be simple enough to print on a
confirmation.

**Services:** Three tiers, based on days before check-in: seven or
more days — free. Two to six days — fifty percent of the room total,
round half up. Zero to one days, or after the check-in date — the
first night. No-show is the first night, same as a same-day cancel.
It lives as a pure function in domain: total room cents, first-night
cents, check-in, cancel date in; fee cents out. Boundary days get
unit tests.

**CLI/Web:** And the folio handling?

**Services:** On cancel or no-show we void the room and tax charges —
void, not delete, so the audit trail survives — and post the fee as
its own `cancellation_fee` charge if it's above zero. Deposit stays as
a payment, so the balance immediately shows refund owed or amount
still due. Same pattern everywhere: charges and payments are voided,
never deleted.

**Lead:** Seasonal pricing.

**Services:** Rate rules per room type with an inclusive date range
and a priority. Highest priority covering the night wins; tie goes to
the most recently created rule; no covering rule means base rate.
Priority layering is how an owner thinks: base, summer on top,
holiday weekend on top of that. Quotes price night by night, so a
stay crossing a season boundary is exact.

**Core:** Storage. One SQLite file, `Store` class, autocommit mode
with explicit transactions: `BEGIN IMMEDIATE` outermost, savepoints
nested, rollback on exception. Foreign keys on, indexes on the FKs
and on `reservations(room_id, check_in, check_out)`. Thread-safe via a
re-entrant lock because the web server is threaded. Every mutating
service method runs in a transaction, so the overlap check and the
insert are atomic — no double-booking race between the CLI and a
browser tab.

**Lead:** Why local-first SQLite rather than a hosted service?

**Lead (continuing):** Because that's the product. Small properties
are tired of per-room monthly subscriptions and their guest data
living on someone else's server. One file they own, works offline at
the desk, backup is copying a file. That is also our pricing story:
one-time $49, no subscription, no per-room fees, no commissions.
Positioned against cloud PMS subscriptions, $49 once is an easy yes,
and against spreadsheets we win on double-booking protection, folios,
and month-end reports. MIT license, standard library only — nothing
to install from a registry, nothing phoning home.

**CLI/Web:** Interfaces. CLI mirrors the service surface one-to-one:
init, demo, settings, room-type, room, rate, guest, quote,
availability, reservation lifecycle, charge, payment, folio,
housekeeping, maintenance, dashboard, occupancy, arrears, export,
import, serve. `--db` flag with `HOTELDESK_DB` fallback. Errors to
stderr, exit 1, money formatted for humans.

Web dashboard: stdlib `ThreadingHTTPServer`, server-rendered pages —
dashboard, rooms, reservations, guests, housekeeping, reports — with
POST forms for the operational actions. Security is not optional:
bind localhost by default; binding beyond localhost without a token
is refused outright. Token via `HOTELDESK_TOKEN`, accepted as an
HttpOnly cookie, Bearer header, or one-time `?token=` that sets the
cookie; constant-time compare; CSRF field on forms when cookie auth
is used; Host-header allowlist; CSP and the usual security headers;
everything HTML-escaped; 1 MB body cap; no stack traces to the
client.

**Reports/CSV:** CSV is the integration surface. Export every table,
with a formula-injection guard — cells starting with `=`, `+`, `-`,
`@`, tab, or CR get a leading apostrophe so a guest name can't become
a spreadsheet formula. Import validates the header, runs atomically —
any bad row, whole import rolls back with the errors listed — and
reservation imports re-check overlap and capacity through the same
rules as interactive booking. No back door around the booking rules.

**Docs:** Documentation and packaging are English only, fictional
examples only, no personal details anywhere. README with Windows
install/run/build-exe flow plus pip, PRD, architecture, user guide
with the full command reference, security doc, this transcript, and a
fictional demo-data example. Demo seed in code: three room types,
eight rooms, one rate rule, five guests, reservations in checked-in,
future, and past states — and it refuses to seed over existing data.

**Services:** Lifecycle details to lock down: check-in only from
`reserved`, room must not be out of order. Check-out only from
`checked_in`; it marks the room dirty and creates the housekeeping
task in the same transaction. Completing housekeeping returns a
dirty or cleaning room to clean. Maintenance resolve stamps the date,
reopen clears it. Charges refused on cancelled/no-show folios except
the cancellation fee itself. Deposits post as a payment with reference
"deposit" so the folio balance is right from minute one.

**Lead:** Testing. Every builder writes thorough tests for their
modules — target 120-plus total. Temporary databases, no network
except a localhost ephemeral port for web tests. Domain boundaries —
cancellation days, money parsing, overlap truth table — get exact
cases, not vibes.

**Core:** And the build order: errors and domain first since everyone
imports them, then store, services, reports/CSV, CLI/web, docs last
against the frozen SPEC so the guide matches the commands exactly.

**Lead:** Decisions locked:

1. Integer cents everywhere; basis-point percentages, round half up.
2. Half-open nights `[check_in, check_out)` for booking, pricing,
   availability, and occupancy.
3. Cancellation: 7+ days free, 2–6 days 50% of room total, 0–1 days
   or no-show first night; void-and-repost folio handling.
4. Seasonal rates by priority, tie to newest rule, else base rate;
   per-night pricing.
5. Local-first SQLite, transactional service layer as the only write
   path, void-instead-of-delete audit trail.
6. Web dashboard localhost by default; token required beyond
   localhost, with CSRF, Host allowlist, and security headers.
7. CSV export with formula-injection guard; atomic import that
   re-validates booking rules.
8. One-time $49 positioning, MIT license, standard library only,
   English documentation, fictional demo data.

Build to the SPEC. Report back with files and test counts; nobody
claims a result they didn't run.
