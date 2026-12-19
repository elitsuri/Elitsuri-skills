# SalonDesk Pro - Kickoff Meeting Transcript

TITAN Software Labs, product kickoff for SalonDesk Pro version
1.0.0. Participants are recorded by role only. All example figures
discussed are fictional.

**Attending:** Product Lead (chair), Core Engineer, Reports
Engineer, Interface Engineer, QA Lead, Security Reviewer.

## Agenda

1. Problem statement and target salon.
2. Local-first architecture and packaging.
3. Money model: integer cents, net prices, VAT.
4. Booking conflict rules: stylist and station.
5. Packages, gift cards, stock, and no-show semantics.
6. Commissions and revenue definitions.
7. Web dashboard security defaults.
8. Scope cuts, risks, and action items.

## Transcript

**Product Lead:** The product is SalonDesk Pro: management software
for one beauty salon or barbershop. The pain we are solving is not
"salons need software" in the abstract. It is specific: the same
stylist or the same chair booked twice, prepaid packages tracked on
cards, retail stock that never matches the shelf, gift cards with
no balance record, and month-end commission arguments. If we fix
those five things exactly, we have a product. Everything else is
supporting cast.

**Core Engineer:** And the shape is the same proven shape as our
other desk products: Python 3.11 plus, standard library only, one
SQLite file, CLI plus a local web dashboard over one shared domain
core. No account, no subscription, no network dependency. The salon
owns its client list in a file it can copy.

**Product Lead:** Pricing position is a one-time $49 for a single
business, in the marketplace listing, not in the software. No
activation server, no phone-home. We compete against a monthly
subscription; the pitch is pay once, own your data, keep working
when the internet is down.

**Interface Engineer:** Packaging needs to be Windows-first. Unzip,
`install.bat`, `run.bat`, and an optional `build-exe.bat` that
builds `dist\salondesk-pro.exe` locally with PyInstaller. No
prebuilt EXE in the package - what the buyer runs is what they can
read. Same package installs with pip on Linux and macOS, plus a
Dockerfile for the dashboard.

**QA Lead:** Agreed, with one condition: the demo seed is fictional
and labelled fictional everywhere, and `demo` is idempotent: if
clients already exist it inserts nothing. A buyer exploring the
product must not be able to disturb a real salon by following the
quick start twice.

**Product Lead:** Accepted, that is already in the spec. Money
next, because salons quote prices including VAT and argue about
cents.

**Core Engineer:** Proposal: all money is integer cents, everywhere,
no floats. Prices are entered net of VAT - `--price-cents 8500` is
85.00 before VAT. Percentages are basis points: VAT defaults to
1800 bp (18 percent), with a `--vat-bp` override on manual charges
and `--commission-bp` per stylist. VAT cents are round-half-up of
net times rate over 10000, computed once when the charge is
created and frozen on the charge. So the haircut is
8500 net, 1530 VAT, 10030 gross, forever, even if the price list
changes next month.

**Reports Engineer:** Freezing the VAT amount on the charge is what makes
revenue honest. If I recomputed VAT from today's rate, last
quarter's report would change under the owner's feet. Charged
totals come from the frozen charge rows; paid totals come from
payment rows; they measure different things and we report both.

**QA Lead:** Rounding edge: net 999 at 18 percent. 999 times 18 is
17982, over 100 is 179.82, round-half-up gives 180, gross 1179.
That goes in the test suite as a named case, plus a zero-VAT case
and a half-cent-exact case so nobody "fixes" the rounding later.

**Interface Engineer:** One usability risk: prices net, payments
gross. Front desk will type the gross amount into a price flag at
least once. Mitigation is documentation - the user guide leads with
that rule and a worked example - and error messages that show the
exact outstanding gross amount when a payment is refused.

**Product Lead:** Booking conflicts. What exactly is exclusive?

**Core Engineer:** Two resources: the stylist and the station. An
appointment occupies [start_at, end_at), where end_at is start
plus the service duration at booking time. Two scheduled
appointments that overlap may share neither stylist nor station.
Back-to-back is allowed - ending at 10:45 and starting at 10:45 is
not an overlap. Cancelled, completed, and no-show appointments
never block. Reschedule re-runs the same check excluding itself.

**QA Lead:** And the check and the insert happen inside one
`BEGIN IMMEDIATE` transaction, so the dashboard and a CLI command
racing for the same slot cannot both win. I want a concurrency test
that proves one of them gets the conflict error.

**Reports Engineer:** Note we are deliberately not making the
client an exclusive resource. A client can legitimately have a
colour processing while a second service is booked, and salons
asked for flexibility there. Stylist and station are the physical
constraints; those are the ones that cause a scene at the door.

**Product Lead:** Packages. Ten haircuts, prepaid.

**Core Engineer:** A package belongs to one client, with
total_sessions, used_sessions, optional expiry, and a purchase
charge created when it is sold. Completing an appointment with
`--package` consumes exactly one session and creates no service
charge. Completing without a package creates exactly one charge.
Never both, never neither - that is invariant three in the spec,
and it is the one that prevents both double-charging and free
haircuts.

**QA Lead:** Failure cases to test: consuming an exhausted package,
another client's package and an expired package. All refused atomically, appointment still
scheduled, sessions unchanged.

**Product Lead:** Gift cards.

**Core Engineer:** Gross amounts, because that is how gift cards
work in the real world: sold for 200.00, redeems 200.00. Issue
takes a code the salon chooses, an amount, and an optional client
to associate it with. Issuing creates no charge by itself; the
guide shows recording the sale as a zero-VAT manual charge so the
money is in the books. Redemption targets a specific charge and
cannot exceed the card balance or the outstanding amount; with no
amount given it redeems the smaller of the two. Balance decrement
and the payment row land in one transaction.

**Reports Engineer:** And a redemption is recorded as a payment on
the charge, so arrears and monthly payments stay honest. The
dashboard also shows outstanding gift-card liability, so sold but
unredeemed cards are never forgotten.

**Product Lead:** Stock and retail.

**Core Engineer:** Products have SKU, net price, net cost, stock,
and reorder level. `sell` decrements stock and creates the charge
in one transaction; selling more than exists is refused in full,
stock never goes negative. Every change - initial stock, sale, or
manual adjustment with its reason - writes an append-only
stock-movement row. Low-stock is stock at or
below reorder level.

**QA Lead:** The movement trail matters. "Stock is wrong" with no
trail is how shrinkage hides; every delta is logged, and the guide
tells owners to always pass `--reason` for manual adjustments.

**Product Lead:** No-shows.

**Interface Engineer:** Marking no-show frees the slot and, only if
a fee is given, creates a charge for that net fee amount. Default
is no fee. Whether to charge, and how much, is salon policy; we
record it consistently and it lands in arrears like any other
charge. We do not send the client any message about it - messaging
is out of scope entirely.

**Product Lead:** Commissions - the month-end argument.

**Reports Engineer:** Definition: commission is earned on completed
appointments in the date range, at the booked net price snapshot,
times the stylist's rate in basis points, rounded half-up. Not on
bookings that never happened, and not on gross. The report shows
completed count, service revenue, and commission per stylist, so
the arithmetic can be checked line by line.

**Core Engineer:** The appointment itself carries the stylist and
the price snapshot, so commission needs no charge attribution.
Package-session completions count at the booked price like any
other completion - the stylist did the work - while the package
purchase charge itself earns no commission. That is consistent
and we will say so in the guide.

**Product Lead:** Dashboard security defaults.

**Security Reviewer:** Default bind 127.0.0.1 port 8765, this
machine only. The token comes from `SALONDESK_TOKEN` when set -
24-plus random characters recommended before binding beyond
loopback - otherwise a random token is generated and printed at
startup. Constant-time comparison, an `HttpOnly`,
`SameSite=Strict` cookie holding an HMAC of the token (never the
token itself), HMAC-derived CSRF tokens on every mutating form,
Host validation on loopback binds, restrictive CSP and the usual
headers, a 64 KB body cap, and HTML escaping everywhere. CSV
export neutralises spreadsheet formula injection. Docker binds
0.0.0.0 inside the container, so the Dockerfile comment tells the
operator to set their own token there.

**Interface Engineer:** And the web layer calls the same core
functions as the CLI. No SQL in the web module, no side doors
around conflict, stock, or overpay rules.

**Product Lead:** Scope cuts, so we ship. No online booking, no
payment processing, no messaging, no payroll or tax filing, no
multi-location sync, no per-user accounts. The waitlist is a list
front desk works manually; we do not auto-message anyone. Those
are non-goals in the PRD, written down so they stay cut.

**QA Lead:** Risks from my side: import is the dangerous surface.
CSV and snapshot import validate everything - types, ranges,
references, and every invariant - before writing, all-or-nothing,
and `--replace` is required to load over existing data. Round-trip
tests: export, import into a fresh database, figures identical to
the cent.

**Security Reviewer:** My residual risk is the owner exposing the
dashboard to the internet because it "works from home that way".
We cannot stop them, but the refusal to bind without a token, the
firewall guidance, and the plain "do not port-forward" language in
the security doc are the honest mitigations.

**Reports Engineer:** And the single-machine risk: the laptop is
the business. One-file snapshots, CSV export, and a user guide that
treats backup as a habit, not an afterthought.

**Product Lead:** Decisions recorded: local-first single SQLite
file; standard library only; integer cents with net prices and 18
percent default VAT frozen per charge; stylist and station as
exclusive resources with back-to-back allowed; package completion
consumes one session and charges nothing; gift cards gross,
redeemed against a specific charge; stock never negative with
reasoned adjustments; no-show fee optional and off by default;
commission on completed appointments at booked net price;
dashboard loopback by default, always token-authenticated; $49
one-time positioning
in the listing only.

## Action items

- **Core Engineer:** domain core and schema per `docs/SPEC.md`,
  invariants enforced transactionally, demo seed fictional and
  idempotent against existing data.
- **Reports Engineer:** dashboard, schedule, arrears, commissions,
  revenue, statement, and low-stock reports from source rows only.
- **Interface Engineer:** CLI with the global `--db` contract and
  the token-authenticated dashboard over the shared core; Windows
  install/run/build scripts in the packaging step.
- **QA Lead:** invariant, money-rounding, conflict-concurrency,
  transfer round-trip, and web auth/CSRF test suites.
- **Security Reviewer:** verify token, session, CSRF, header, Host,
  and CSV-neutralisation behaviour against `docs/SECURITY.md`.
- **Product Lead:** PRD, specification, architecture, security,
  and user-guide documents consistent with the decisions above;
  marketplace listing carries the price.
