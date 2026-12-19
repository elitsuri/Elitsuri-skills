# VetDesk Pro — Product Requirements

## Problem

Small veterinary clinics often run their front desk on a mix of paper
appointment books, spreadsheets and memory. The recurring failures are
concrete:

- Two patients get booked with the same veterinarian at the same time.
- Vaccination boosters fall due with nobody noticing until the owner calls.
- A pet's balance (charges minus payments) is reconstructed by hand, and
  outstanding amounts are easy to lose track of.
- Consumables run out because stock levels live in someone's head.
- Client and patient data sits in a cloud service the clinic does not
  control, behind a subscription it must keep paying to see its own records.

## Users

- **Receptionist** — books appointments, checks patients in, takes payments,
  answers "when is the next booster due?" and "what is the balance?".
- **Veterinarian** — sees the day's schedule, records vaccinations and
  charges during or after a visit.
- **Clinic owner/manager** — reviews arrears, low stock and the dashboard;
  owns the data file and its backups.

All three may be the same person in a one-vet practice. The product must be
usable by non-technical staff after a short walkthrough.

## Product

A local-first clinic management program:

- Single SQLite database file; no server, account or subscription required.
- Command-line interface for every operation, scriptable and auditable.
- Optional token-protected local web UI (loopback by default) with a small
  JSON API for the front-desk screen.
- Python 3.11+ standard library only — nothing to download, nothing that
  breaks when a package registry is unreachable.
- Money as integer cents end to end; balances are exact.

## Scope (version 1.0)

1. Owners, pets (species, breed, sex, birth date, weight, notes) and staff
   (vet, nurse, receptionist).
2. Appointments with vet double-booking prevention and a strict status
   lifecycle (`scheduled`, `checked_in`, `in_progress`, `completed`,
   `cancelled`, `no_show`).
3. Vaccination records with computed due dates and a due/overdue report.
4. Charges, payments, per-pet balance and an arrears report.
5. Supplies with reorder levels and a low-stock report.
6. Dashboard and daily schedule reports.
7. CSV import/export with spreadsheet formula-injection protection.
8. Fictional demo dataset for safe evaluation.

## Non-goals

- No cloud sync, multi-branch replication or remote access product. The web
  UI is a local front-desk screen, not an internet-facing portal.
- No medical record system: no diagnosis coding, lab results, imaging or
  prescription management. Notes fields are free text only.
- No payment processing, invoicing/tax documents or accounting exports
  beyond CSV. VetDesk Pro records that a payment happened; it never moves
  money.
- No owner-facing booking page, reminders by SMS/email, or marketing tools.
- No user accounts or role-based permissions inside the app; access control
  is the operating system account plus the web token (see SECURITY.md).

## Success criteria

- A receptionist can book, check in, charge and take payment for a visit
  without touching a spreadsheet.
- Double-booking a vet is impossible through any interface (CLI, web, API).
- Every vaccination that is due or overdue in the next 30 days is one
  command away.
- The clinic can copy one file to back up everything, and can read its data
  with any SQLite tool — no lock-in.
