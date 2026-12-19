# RepairDesk Pro — Design Meeting Transcript

Working transcript of the design session that produced `docs/SPEC.md`.
Roles: Product Lead, Core Engineer, Services Engineer, CLI Engineer,
Web/Docs Engineer, QA, Reviewer. Decisions below are the ones
implemented; where the team disagreed, the resolution and reasoning
are recorded. No customer data, results, or metrics are referenced —
this is a design discussion for a new product.

---

**Product Lead:** Scope check. One shop, one machine, offline. If a
feature needs an account or a server we operate, it is out of v1.
What is the smallest thing that runs a repair shop's whole day?

**Services Engineer:** Intake, diagnosis, estimate approval, repair
with parts, pickup, payment, warranty return. Plus the three
questions every owner asks: what is overdue, who owes me money, what
parts am I running out of.

**Core Engineer:** Then the data model is customers, technicians,
devices, parts, tickets, ticket parts, payments, and an event log.
Python standard library only, one SQLite file. Money as integer cents
— I do not want float rounding anywhere near a balance.

**CLI Engineer:** Agreed, but the CLI accepts `49.90` and formats back.
Nobody should type cents.

**Product Lead:** Status workflow. Fixed table, no free-form statuses?

**Services Engineer:** Fixed. `received → diagnosing →
awaiting_approval → in_repair → quality_check → ready → delivered`,
plus `cancelled` from the working states. Delivered and cancelled are
terminal. Every transition writes an audit event.

**QA:** What about skipping approval? A walk-in who says "just fix it"
should not need a fake estimate.

**Services Engineer:** If no estimate was ever set, `diagnosing →
in_repair` is allowed directly. But once you go to
`awaiting_approval`, moving to `in_repair` requires the estimate to be
approved, and editing the estimate resets approval. That closes the
"approve 100, charge 300" hole.

**Reviewer:** Cancellation and parts. If a ticket is cancelled, parts
go back to stock. What stops a double restock?

**Core Engineer:** Cancellation is terminal, so a second cancel is an
illegal transition, not a second restock. Part lines stay on the
ticket flagged `stock_returned`, excluded from charges, so the history
is still readable. Restock happens in the same transaction as the
status change.

**QA:** Same part added twice at different prices — the part's price
changed between the two adds.

**Services Engineer:** Unique `(ticket_id, part_id)`. Same snapshot
price merges quantity; different price is an error telling the user
to remove the line first. I argued for separate lines, but unique
lines keep totals and removal unambiguous, and the error path is rare
and explainable. Resolved: unique line, explicit error.

**Product Lead:** Arrears definition. Delivered-and-unpaid only, or
anything unpaid?

**Services Engineer:** I proposed delivered/ready only. CLI Engineer
pushed back: a job in repair for three weeks with a deposit shortfall
is exactly what the owner wants to see.

**CLI Engineer:** Compromise: non-cancelled, non-`received`, balance
above zero, largest first. Intake-stage tickets are excluded because
nothing is owed yet in any meaningful sense; everything past intake
counts.

**Product Lead:** Accepted, and we document the rule wherever arrears
is mentioned, since "arrears" alone is ambiguous.

**QA:** Warranty claims. How do we keep the balance at zero without
special cases in every report?

**Core Engineer:** By construction: claim tickets force labor to 0 and
snapshot parts at price 0. Total is 0, balance is 0, reports need no
warranty branch. A claim cannot spawn another claim, and claiming
outside `delivered_on + warranty_days` is an error.

**Reviewer:** Technician capacity — hard block or warning?

**Services Engineer:** Hard block. Assignment fails when open tickets
reach `max_open_tickets`, and archived technicians cannot be assigned.
A warning nobody reads is how one technician ends up with everything.

**Web/Docs Engineer:** Web UI security. My proposal: loopback bind by
default; non-loopback bind without a token is refused at startup, not
warned about. Token from `--token` or `REPAIRDESK_TOKEN`; on loopback
with no token we generate an ephemeral one and print it once, so the
UI is never unauthenticated by accident.

**Reviewer:** Printing a token to stdout — is that a leak?

**Web/Docs Engineer:** It is the only channel the operator definitely
controls, it happens once, and the alternative is an unauthenticated
UI or a token in a URL. Tokens never go in URLs, links, or logs;
request logging strips query strings. Login exchanges the token for a
server-side session cookie, `HttpOnly` and `SameSite=Strict`, forms
carry CSRF tokens, and the JSON API takes Bearer tokens only — a
cookie alone gets 401, so CSRF cannot reach the API.

**QA:** Add Host-header allowlist for DNS rebinding, per-IP throttling
after 10 failed logins in 5 minutes, 64 KB body cap, and the standard
header set — CSP, nosniff, frame denial, no-referrer. And everything
user-typed gets HTML-escaped; I will test stored XSS through a
customer name.

**Web/Docs Engineer:** Accepted. One open point: wildcard bind
`0.0.0.0` with a token — Host check cannot know the LAN address, so
any Host is accepted there and we document it. The token is the
control in that configuration.

**CLI Engineer:** CSV import: abort the whole file on the first bad
row, or load what we can?

**QA:** Load what we can, report row errors. But exact-duplicate
payments — same ticket, amount, date, method, note — must be skipped
and reported, or re-importing a file double-counts revenue. And
exports need formula-injection guarding for spreadsheet safety.

**Product Lead:** Demo data?

**Services Engineer:** Fictional, `DEMO`-prefixed, covering several
statuses including one overdue, one ready with arrears, one delivered
inside warranty. Refuses to run if customers already exist.

**Reviewer:** Reporting honesty: turnaround average must show its
denominator, and empty periods must say "no data", not print 0.0 as
if it were a measurement.

**Product Lead:** Agreed across all reports. Final check — anything
that exposes personal data or phones home?

**Core Engineer:** No telemetry, no network except the web UI the user
starts, demo data fictional. Docs and code comments in English only.

## Decisions summary

1. Stdlib-only Python, single SQLite file, integer cents, ISO dates.
2. Fixed status workflow with audit events; estimate approval gates
   `awaiting_approval → in_repair`; editing an estimate resets approval.
3. Parts: atomic stock decrement, price snapshots, unique line per
   ticket+part, cancellation restocks exactly once via terminal state.
4. Arrears = non-cancelled, non-`received`, balance > 0, largest first.
5. Warranty claims are zero-priced by construction; claims cannot
   spawn claims.
6. Technician capacity is a hard assignment block.
7. Web UI: loopback default, token required off-loopback, ephemeral
   token printed once on loopback, session cookie + CSRF for pages,
   Bearer-only API, Host allowlist, auth throttling, 64 KB body cap,
   security headers, escaped output.
8. CSV: row-level import errors, duplicate-payment detection,
   formula-injection guard on export.
9. Reports show denominators; demo data is fictional and guarded.

## Action items

- Core Engineer: domain rules, store schema, transactions, CSV I/O.
- Services Engineer: ticket lifecycle, estimates, parts, payments,
  warranty, reports.
- CLI Engineer: full command set, `--json` reads, exit-code contract,
  demo seeding, `serve` wiring.
- Web/Docs Engineer: web UI/API per the security decisions above;
  README, PRD, architecture, security, and user-guide docs.
- QA: workflow/stock/money edge cases; web auth, CSRF, XSS, header,
  throttling, and body-cap tests over real loopback HTTP.
- Reviewer: independent pass over the diff against SPEC.md before
  packaging; verify no personal data and English-only documentation.
