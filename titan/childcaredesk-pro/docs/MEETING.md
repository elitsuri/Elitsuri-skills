# ChildcareDesk Pro — Team Meeting Transcript

Date: 2026-12-19. Product: ChildcareDesk Pro, local-first management
software for kindergartens, nurseries, and after-school centers.
Price decision: $49 one-time.

Participants (real build team for this run): Lead (specification,
integration, packaging, release), Builder A (core: errors/domain/store),
Builder B (services), Builder C (reports/CSV), Builder D (CLI/web),
Builder E (documentation/packaging), QA (verification), Independent
Reviewer (security/correctness audit), Fixer (review findings).

## Kickoff (Lead)

Lead: The catalog already covers clinics, hotels, fleets, pharmacies,
and repair shops. The uncovered, high-pain niche is childcare: groups
with legal capacity and staff ratios, pickup authorization (a safety
feature, not a nicety), attendance, monthly tuition with sibling
discounts, waitlists, incidents, and document/immunization expiry.
One bounded deliverable this run: a complete product, tested, reviewed,
packaged, pushed, and listed. Python standard library only, SQLite,
integer cents, English documentation only, fictional demo data only.
The interface contract is docs/SPEC.md; each builder owns disjoint
files so the team can work in parallel without merge conflicts.

## Builder reports

Builder A (core): Delivered errors, domain validators, and the SQLite
store: 16 tables, seeded settings, CHECK constraints mirroring the
domain enums, a partial unique index guaranteeing one non-voided
tuition charge per child per period, BEGIN IMMEDIATE transactions with
nested savepoints. Decision: `one`/`all` return plain dicts so services
never leak sqlite Row objects. 51 tests passing.

Builder B (services): Delivered the full business layer: enrollment
with capacity and inclusive age-month bounds checked inside the
transaction, pickup restricted to linked guardians with can_pickup,
idempotent monthly tuition generation, sibling discount by shared
primary guardian (first child full price, later children discounted),
late-pickup fees in 15-minute blocks after a grace window, waitlist
offers/promotion, payments that can never overpay a charge. Decisions:
late-fee charges carry no tax; already-billed children are reported in
skipped_child_ids on re-runs so billing is safe to repeat. 74 tests
passing.

Builder C (reports/CSV): Delivered dashboard, occupancy, staff-ratio,
attendance, arrears, billing, waitlist, expiry, incident, and children
reports, plus CSV export/import for all 16 tables. Decision: the
formula-injection guard is reversible (export prefixes a quote, import
strips exactly one), so values round-trip byte-for-byte while
spreadsheets stay safe. Import is atomic; a full snapshot restores into
a fresh database. 38 tests passing.

Builder D (CLI/web): Delivered the full CLI (global --db before the
subcommand) and the local web interface: token auth with HttpOnly
SameSite=Strict cookie, Bearer support, Host allowlist on loopback,
CSRF HMAC on POSTs, strict security headers, 64 KiB body cap, HTML
escaping everywhere. Decision: query-token login serves the page and
sets the cookie instead of redirecting, so the token does not linger in
redirect chains. 24 tests passing, including real-HTTP checks.

Builder E (docs/packaging): Delivered README, PRD, architecture,
security, and user guide, pyproject, license, Makefile, Dockerfile,
and fictional demo-data.json. Flagged honestly: the spec fixes command
names but not every flag spelling, so docs give concrete commands only
where the form is defined and point to --help elsewhere rather than
inventing flags. Noted a placeholder homepage URL in pyproject for the
lead to resolve before publishing.

## QA and independent review

QA and the independent reviewer run after integration; their findings,
the fixer's changes, and the final verified test count are recorded in
docs/REPORT.md. Release rule agreed by the team: no push and no store
listing until tests pass and the independent review is GO (or every
finding is fixed with regression tests and re-verified by the lead).

## Decisions log

- $49 one-time price; local-first, no cloud account, no subscription.
- Pickup authorization is enforced in the service layer, not just UI.
- Monthly tuition generation is idempotent by construction (partial
  unique index plus skip reporting).
- Sibling discount applies from the second child sharing a primary
  guardian, ordered by child id for determinism.
- No prebuilt EXE: the build machine is Linux; build-exe.bat produces
  one on Windows via PyInstaller.
- Operations tool only: not medical, legal, or regulatory advice.
