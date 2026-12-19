# LawDesk Pro — User Guide

## Concepts

- **Client** — a person or company the office represents. An ID number, when
  given, must be unique.
- **Matter** — one case/file for a client, with area, court, case number,
  opposing party, responsible attorney and hourly rate.
- **Deadline** — a dated obligation on a matter: hearing, filing, response,
  payment, meeting or other. Hearings for the same attorney may not overlap.
- **Time entry** — billable (or non-billable) minutes on a matter.
  `bill-time` converts all unbilled billable minutes into a single charge.
- **Charge** — net amount + VAT (18% default). Voiding returns billed time.
- **Payment** — money received against a matter. Balance = charges − payments.
- **Trust entry** — client money held by the office, tracked separately from
  fees. Withdrawals, fee transfers and refunds cannot exceed the balance.

## Daily routine

1. `lawdesk overdue` — anything past due needs attention first.
2. `lawdesk deadlines --days 7` — the coming week.
3. Log time as you work: `lawdesk log-time <matter> <minutes> "<note>"`.
4. Bill weekly: `lawdesk bill-time <matter>`, then `lawdesk arrears` for
   collection follow-up.
5. Before accepting a new client: `lawdesk conflict-check "<name>"`.

## Web UI

`lawdesk serve` prints a localhost URL with an access token. The dashboard
shows open matters, overdue/upcoming deadlines, open debt, unbilled hours
and trust total, plus matter and client tables and an add-client form.
JSON: `/api/dashboard`, `/api/deadlines` (token via `?token=` or the
`X-LawDesk-Token` header).

## Backup

Copy the SQLite file (`~/.lawdesk/lawdesk.db` by default) or export CSV:
`lawdesk export clients > clients.csv`, `lawdesk export matters > matters.csv`.

## Limits

Single office, single database file; concurrent multi-user editing over a
network share is not supported. Deadlines must be verified against the
official court system.
