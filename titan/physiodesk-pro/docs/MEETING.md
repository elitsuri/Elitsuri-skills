# PhysioDesk Pro - Kickoff Meeting Transcript

TITAN Software Labs, product kickoff for PhysioDesk Pro version 1.0.0.
Participants are recorded by role only. All example figures discussed
are fictional.

**Attending:** Product Lead (chair), Core Engineer, Reports Engineer,
Interface Engineer, QA Lead, Security Reviewer.

## Agenda

1. Problem statement and target clinic.
2. Local-first architecture and packaging.
3. Money model: integer agorot, gross prices, 18% VAT split.
4. Scheduling conflict rules: therapist, room, patient.
5. Treatment plans, packages, insurer claims, waitlist semantics.
6. Reports, CSV/snapshot safety, web dashboard security.

## Transcript

**Product Lead:** Small physiotherapy clinics run on paper diaries,
spreadsheets and memory. Sessions prescribed by an HMO get lost,
packages expire unnoticed, no-shows are never charged, and nobody can
say whether pain scores actually improved. We build one local tool
that owns the whole loop: patient, plan, appointment, session note,
charge, claim, report. Price point $49, fully local, no account, no
cloud. The clinic's data never leaves its computer.

**Core Engineer:** Single Python package, standard library only,
SQLite file. CLI and web dashboard are thin front ends over one
services layer, so a rule holds in both. Money is integer agorot,
prices are gross including VAT; net is round-half-up of gross divided
by 1.18 and VAT is the remainder, so the split always sums exactly.

**QA Lead:** Scheduling must be conflict-safe across three resources:
therapist, room and patient, inside the therapist's working hours.
Completing a session consumes exactly one plan session and, when a
package pays, exactly one package session. Double completion must be
impossible, including from two processes at once.

**Security Reviewer:** Then transactions need BEGIN IMMEDIATE with the
state check inside the write transaction, not a process-local lock.
CSV export must neutralize spreadsheet formula injection, including
the minus-digit DDE trick. Snapshot import must require the complete
table set; a partial file must never wipe a live database. The web
dashboard stays read-only, token-authenticated, loopback by default,
with escaped HTML and strict security headers.

**Reports Engineer:** Reports answer the owner's questions: revenue
gross/net/VAT and collected, therapist utilization against working
minutes, no-show rate with its denominator, plan completion, average
pain improvement from intake to latest, arrears aging counting only
charges already due, unredeemed package liability, and insurer claim
totals. One claim per treatment plan, enforced in the schema.

**Interface Engineer:** Argparse CLI with a demo seed so a buyer sees
value in one command; read-only web dashboard for the front desk.
Windows packaging: install.bat, run.bat, build-exe.bat producing a
single-file EXE with PyInstaller on the buyer's machine. We state
honestly that no prebuilt EXE ships in the zip.

**Product Lead:** Agreed. Acceptance gates: full test suite green,
independent QA and security review with all high and medium findings
fixed and regression-tested, packaged-copy smoke test, English-only
documentation, fictional demo data only. Ship it.
