# ClientBack — Product Requirements Document

## Problem

Beauty businesses (hair salons, cosmeticians, nail studios) lose
clients silently. A regular simply stops coming — she moved, tried
someone else, got busy, or forgot. The owner notices weeks or months
later, if at all, and by then a warm personal message feels awkward.
Acquiring a new client costs far more than inviting an existing one
back, yet owners have no simple daily list of who is drifting away.

Generic CRM tools solve this with subscriptions, cloud accounts, and
marketing automation that small studios neither want nor trust with
their client list. A fixed "not seen in 60 days" rule is also wrong:
a gel-nails client is lost after 6 weeks, while a highlights client
is perfectly on schedule at 6 weeks.

## Target user

A solo practitioner or small studio owner (1–5 staff) who keeps
client details in her phone or a notebook, communicates by WhatsApp,
and wants a two-minute morning routine, in Hebrew, on her own
computer, with no subscription and no data leaving the machine.

## Product concept

ClientBack learns each client's own visit rhythm from her visit
history and produces a daily "who to invite back today" list:
clients who are overdue relative to themselves, each with a warm,
personal, ready-to-send Hebrew WhatsApp message. The owner copies
the text, sends it from her own WhatsApp, and marks it sent.
ClientBack never sends messages itself — the personal touch and the
owner's own number are the point.

## Requirements

### Must have (v1.0, delivered)

1. Clients: name, phone, birthday. Add, list, search, view, delete.
2. Visit log per client: date, treatment, amount.
3. Computed typical visit interval per client (median gap).
4. Daily due/win-back list: clients overdue vs their own rhythm,
   most overdue first, each with generated message text.
5. Birthdays this week, with greeting text and turning age.
6. Mark-as-sent with a 30-day dedup cooldown (override with force).
7. Statistics: clients returned after a message (visit within
   30 days), most loyal clients, revenue by treatment this month.
8. Dashboard with headline numbers.
9. Fictional demo seed, relative to today, empty-database only.
10. CSV export/import (clients, visits, messages).
11. Persistent local storage (single SQLite file).
12. CLI for every operation; Hebrew RTL local web UI,
    token-protected.
13. Python 3.11+ standard library only; fully local; no network.
14. Extensive automated tests (182).

### Should have (future)

- Editable message templates and salon name signature.
- "Due soon" list for filling tomorrow's gaps.
- Per-treatment default intervals for new clients with one visit.
- Reminder to log visits (data quality is the main risk).

### Explicitly out of scope

- Sending WhatsApp/SMS/email automatically (by design).
- Online booking, payments, inventory, staff scheduling.
- Cloud sync, multi-user accounts, marketing campaigns.
- Storing anything beyond name/phone/birthday/visits/messages.

## Success criteria

- Owner opens the due list each morning and sends 1–5 messages in
  under five minutes.
- Return rate is visible and honest (denominator = clients messaged).
- Zero client data leaves the machine; backup is one CSV export or
  one file copy.
- Works offline, forever, with no subscription.

## Pricing hypothesis

One-time $29. Comparable TITAN local tools are priced in the
$19–$39 band; ClientBack's daily habit loop and revenue statistics
justify the middle of the band.
