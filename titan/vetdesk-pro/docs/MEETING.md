# VetDesk Pro — Design Meeting Transcript

Design discussion for VetDesk Pro 1.0. Participants are project roles, not
customers; no usage figures, testimonials or market claims are made here.
Decisions below are the ones implemented in this release.

**Roles present:** Product Lead, Core Engineer, Services Engineer,
CLI Engineer, Web Engineer, QA Engineer, Reviewer.

---

**Product Lead:** Scope for 1.0: owners, pets, staff, appointments with
double-booking prevention, vaccinations with due dates, charges/payments/
arrears, supplies with low stock, dashboard and schedule reports, CSV
import/export, and a local web UI. Explicit non-goals: cloud sync, medical
records beyond free-text notes, payment processing, owner-facing booking.
Local-first, one SQLite file, standard library only.

**Core Engineer:** Money as integer cents everywhere — database, services,
JSON API. Formatting only at display time via `format_cents`. Booleans and
floats rejected where integers are required; Python's `bool` is an `int`
subclass and that trap has bitten us before. Dates stored as ISO strings so
the raw database stays human-readable and sorts correctly.

**Services Engineer:** Appointment lifecycle as a strict transition table:
`scheduled -> checked_in -> in_progress -> completed`, plus `cancelled` and
`no_show`. Terminal states have no outgoing transitions. Double-booking
check only counts active statuses, and back-to-back slots are allowed —
`start < other_end and other_start < end`, so touching endpoints do not
overlap.

**Reviewer:** Disagreement: should a completed appointment block its slot
retroactively if someone books into the past? **Services Engineer:** No —
completed work happened; blocking would make back-dating records impossible.
Only active statuses block. **Product Lead:** Agreed; document it in SPEC.

**CLI Engineer:** One `--db` flag before the subcommand, consistent verbs,
`--help` on every command. Amounts accepted as decimal text and parsed to
cents by the domain layer, never floats.

**Web Engineer:** Server-rendered HTML, no JavaScript required, no external
resources. Security is the design center, carrying lessons from earlier
products:

- Token on every request — Bearer header, one-time `?token=` visit that sets
  an `HttpOnly; SameSite=Strict` cookie, or that cookie. Constant-time
  comparison.
- POSTs always need the `X-VetDesk-Request: 1` header (cookie auth
  alone is never sufficient) plus a JSON `Content-Type`.
  A token in a POST body is never sole authentication — that is exactly the
  shape a cross-site form can produce.
- `Host` header allowlist for loopback binds (DNS rebinding). Docker mode
  binds `0.0.0.0`, so there the operator must set a strong `VETDESK_TOKEN`;
  that trade-off gets documented loudly in SECURITY.md rather than hidden.
- 64 KiB body cap, GET/POST only, security headers exactly once, every user
  value HTML-escaped, generic 500s, no request logging (tokens ride in the
  first URL and must not land in logs).
- Fresh `Store` per request; threaded server, no shared connection.
- `web.py` imports services/reports/store lazily inside handlers so it can
  be imported and unit-tested standalone while teammates' modules land.

**QA Engineer:** Disagreement: is `?token=` in the URL acceptable at all,
given URLs leak into browser history? **Web Engineer:** It is the bootstrap
mechanism only; after the first visit the cookie carries auth, responses are
`Cache-Control: no-store` with `Referrer-Policy: no-referrer`, and nothing
links out. The alternative — typing a 32-character token into a form on a
loopback page — is worse usability for the same local threat model, and the
header path exists for API clients. **Reviewer:** Accept, with the
documentation stating plainly that the link is a credential.

**QA Engineer:** Test plan: domain validators and money parsing; store
persistence; service rules (conflict, transitions, balance, arrears);
report windows including boundary dates; CSV round-trip and formula guard;
web over real HTTP on an ephemeral port — 401 without token, Bearer and
cookie flows, wrong Host 403, CSRF 403, oversized body 413, escaped pet name
with a script-tag payload, security headers present exactly once, 404/405,
appointment create-then-overlap 201/409.

**Core Engineer:** Vaccination due dates: default booster intervals per
vaccine type (rabies/distemper/parvo 36 months, feline leukemia and other
12, bordetella 6), overridable per record. **Product Lead:** Those are
defaults, not medical advice; the vet can always set the due date
explicitly. Wording in the docs must say "default interval", not prescribe.

**Reviewer:** Demo data must be obviously fictional — example names,
`example.invalid` addresses, labeled demo in the file itself. No invented
testimonials, clinic names or performance numbers anywhere in docs or
marketing copy.

**Product Lead:** Decisions locked. Build order: domain/errors first, then
store, services, reports, CSV, CLI and web in parallel against the agreed
contract, QA throughout, independent review before packaging.
