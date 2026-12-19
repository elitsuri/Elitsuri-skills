# DentalDesk Pro - Project Meeting Record

Project: DentalDesk Pro 1.0.0 (TITAN Software Labs)
Format: design and build review meeting, transcribed from team notes.
Attendees by role: Product Lead, Backend Engineer, CLI/Reports
Engineer, Web Engineer, QA Engineer, Security Reviewer.
Note: this is an internal project record. All clinic examples discussed
are fictional; no real patient or customer data appears in it.

---

**Product Lead:** Goal for this session: lock the v1 scope so builders
stop drifting. DentalDesk Pro is local-first clinic management for
small practices - patients, appointments, treatment plans, lab,
supplies, billing, recalls - CLI plus local web dashboard, SQLite,
stdlib only. Anything that needs a cloud account is out. Who has a
scope fight to pick?

**Backend Engineer:** Money representation. I want integer cents
everywhere, no floats, CLI parses decimal strings exactly. If we let
floats in at the edges we will chase one-cent balance bugs forever.

**CLI/Reports Engineer:** Agreed, but then CSV export must export
cents too, or round-trips drift. I will name the columns `*_cents` so
nobody mistakes them for major units.

**Product Lead:** Locked: integer cents in storage, arithmetic, and
CSV. Display formatting only. Next: appointment conflicts.

**Backend Engineer:** Overlap check per dentist, inside the insert
transaction. Scheduled and confirmed block; cancelled and no-show do
not; completed is history and does not block. Touching intervals are
allowed - a 09:00-09:45 and a 09:45-10:30 must both book, front desks
run back-to-back all day.

**QA Engineer:** I will test exactly that boundary, plus a cancelled
slot being rebooked, plus the same time for a different dentist
succeeding. If the rule is "same dentist, overlapping, active status",
those three cases pin it down.

**Product Lead:** Treatment plans. This is the feature that sells the
product: completing work creates the charge.

**Backend Engineer:** Plan draft, then approved, items pending,
completed, cancelled. Completing an item on an approved plan inserts
the charge in the same transaction and links both ways. Re-completing
errors out. Zero-price items complete without a charge row - an
assessment should not create a 0.00 charge that pollutes arrears.

**CLI/Reports Engineer:** Disagreement: I wanted item completion
allowed on draft plans for walk-ins. But then approval means nothing
and billing starts before the patient agreed to the plan. Walk-ins can
use a manual charge instead. I concede - approved plans only.

**Product Lead:** Recorded. FDI teeth and surfaces validation?

**Backend Engineer:** FDI two digits: permanent quadrants 1-4,
positions 1-8; deciduous quadrants 5-8, positions 1-5.
Surfaces from M, O, D, B, L, I, V, F, stored upper-case, duplicates rejected,
empty allowed for whole-tooth work. Reject anything else loudly;
silent cleanup of clinical notation is how records get corrupted.

**QA Engineer:** Add invalid teeth 19 and 99 and a bogus surface
letter to the test list.

**Web Engineer:** Dashboard auth. My first cut allowed tokenless
serving on any interface for convenience. Security pushed back, and
they are right: patient data on a LAN with no auth is a breach waiting
for a guest Wi-Fi password. Final rule: loopback may run tokenless for
single-machine use; any non-loopback bind without `DENTALDESK_TOKEN`
refuses to start. No warning-and-continue, a hard refusal.

**Security Reviewer:** Confirmed, and the Dockerfile binds 0.0.0.0, so
a container without the token env will refuse - documented in the
README and SECURITY.md so nobody files it as a bug. Token compare is
constant-time, session cookie HttpOnly and SameSite=Strict, CSRF token on
every form, escape all output. Plain HTTP only, so the docs must say
clearly: trusted LAN or put TLS/VPN in front, never raw internet.

**Product Lead:** Billing edge cases. Void protection.

**Backend Engineer:** Charges void with a reason, never delete. If
payments already cover the account such that voiding would drive the
balance negative, void is blocked - that would erase paid history.
Refunds become an explicit manual decision, not a side effect.

**CLI/Reports Engineer:** And arrears is simply open charges minus
payments per patient, largest first, oldest open charge shown, with
patient credit never offsetting another patient's debt. Revenue
report shows charged and paid per month with net, each labelled, so
a clinic owner never confuses money charged with money received.

**Product Lead:** Lab orders and supplies - quick ones.

**Backend Engineer:** Lab status strictly ordered, sent, received,
fitted, one step at a time; cancelling is allowed from any
non-fitted state. I know real labs sometimes skip "sent" in
conversation, but the record should reflect reality; two commands is
cheaper than an audit mystery. Supplies: append-only movement log with
mandatory reason, quantity never negative, low stock at or below
reorder level.

**QA Engineer:** I will test skipping lab states, reversing, negative
stock, and movement log rows matching quantity changes.

**Product Lead:** Recalls.

**CLI/Reports Engineer:** One pending recall per patient per kind;
setting again replaces the due date. Completing schedules the next:
hygiene plus six months, checkup plus twelve, overridable. The weekly
recalls report is the list the front desk actually works from.

**Web Engineer:** Demo mode. Seed through the real service layer so
demo data obeys every rule, refuse if patients already exist. All demo
people labeled fictional, example domains only. No invented
testimonials or results anywhere in README or store copy - the demo is
an illustration, not evidence.

**Security Reviewer:** Also no personal data in the repo at all: no
real names, no employer references, no tokens, no real database file.
Demo JSON mirrors the seed shape and carries a fictional-data notice.

**Product Lead:** Packaging. pyproject with src layout, console script
`dentaldesk`, version 1.0.0, pytest configured. Dockerfile on
python:3.12-slim, non-root, /data volume, port 8765. Makefile with
test, demo, serve, clean. Docs in English only: PRD, SPEC,
ARCHITECTURE, SECURITY, USER_GUIDE, this record. Report written by the
lead after QA and independent review pass - not before, so it reports
verified facts.

**QA Engineer:** Test bar before release: conflicts, plan-to-charge
exactly once, void protection, lab order, stock movements, recall
intervals, cent-exact balances, CSV round-trip and rollback, demo
guard, web token/bind refusal. If a rule is in SPEC.md, a test names
it.

**Product Lead:** Decisions summary: integer cents; conflict rule as
stated; approved-plan-only completion with auto-charge; strict lab
order; append-only stock log; void protection; recall replacement and
default intervals; token mandatory beyond loopback; fictional demo
with overwrite guard; English docs; no cloud, no telemetry, no
patient messaging in v1. Build it.

---

End of record.
