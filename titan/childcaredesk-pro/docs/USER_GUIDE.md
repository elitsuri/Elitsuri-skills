# ChildcareDesk Pro — User Guide

This guide covers day-to-day operation. ChildcareDesk Pro is an
operations tool, not medical, legal, or regulatory advice; always
follow your local childcare regulations.

## Concepts in 60 seconds

- **Group** — a classroom with an age range (in months), a capacity,
  and a children-per-staff ratio target.
- **Child** — starts on the **waitlist**, becomes **enrolled** into a
  group, and eventually **withdrawn** or **graduated**.
- **Guardian** — a parent/carer linked to a child. One guardian can be
  **primary**; each link says whether that guardian may **pick up**
  the child and their emergency-contact order.
- **Tuition plan** — monthly amount, registration amount, and a
  sibling discount. Children are assigned plans for date ranges.
- **Charge / payment** — money owed and money received, always exact
  to the cent. A charge is open, partially paid, paid, or voided.
- **Waitlist** — children waiting for a place, with priority and
  offers that can expire.

## Command-line basics

The global `--db` option always comes **before** the subcommand:

```text
childcaredesk --db center.db dashboard
childcaredesk --db center.db child list
```

Without `--db`, the `CHILDCAREDESK_DB` environment variable is used,
then `childcaredesk.db` in the current folder. Every subcommand has
built-in help — use it for exact argument names:

```text
childcaredesk --help
childcaredesk --db center.db group add --help
childcaredesk --db center.db enroll --help
```

Dates are `YYYY-MM-DD`, times are 24-hour `HH:MM`, billing periods
are `YYYY-MM`, and money amounts are plain decimals like `650` or
`650.50` (no currency symbols or thousands separators). Errors print
as `Error: ...` and nothing is changed when a command fails.

On Windows, `install.bat` sets the software up once and `run.bat`
starts the web interface; `build-exe.bat` produces a standalone
executable. The commands below work the same in a Windows terminal.

## First-time setup

```text
childcaredesk --db center.db init
childcaredesk --db center.db settings
childcaredesk --db center.db set center_name "Sunshine Kindergarten"
childcaredesk --db center.db set currency USD
childcaredesk --db center.db set closing_time 17:00
childcaredesk --db center.db set late_grace_minutes 10
childcaredesk --db center.db set document_warn_days 30
```

Settings reference:

| Key | Meaning | Default |
| --- | --- | --- |
| `center_name` | Display name of your center | My Childcare Center |
| `currency` | Currency label | USD |
| `tax_bp` | Tax rate in basis points (100 = 1%) | 0 |
| `closing_time` | Daily closing time `HH:MM` | 17:00 |
| `late_grace_minutes` | Free minutes after closing | 10 |
| `late_fee_per_15min_cents` | Late fee per started 15 minutes, in cents | 500 |
| `document_warn_days` | Warn this many days before expiry | 30 |

Want to explore first? Load the fictional demo into its own file:

```text
childcaredesk --db demo.db init
childcaredesk --db demo.db demo
childcaredesk --db demo.db dashboard
```

The demo only loads into an empty database, so real data is safe.

## Setting up groups, staff, and plans

Create groups, staff, and tuition plans with the `add` subcommands
(see `--help` on each for its options), then review them:

```text
childcaredesk --db center.db group add --help
childcaredesk --db center.db group list
childcaredesk --db center.db staff add --help
childcaredesk --db center.db staff list
childcaredesk --db center.db plan add --help
childcaredesk --db center.db plan list
```

Assign staff to groups with `assign-staff`. Assignments have start
(and optional end) dates; the same person cannot hold overlapping
assignments in the same group. Staff certification expiry dates feed
the expiry report, so keep them current.

## Adding children and guardians

```text
childcaredesk --db center.db guardian add --help
childcaredesk --db center.db guardian list
childcaredesk --db center.db child add --help
childcaredesk --db center.db child list
childcaredesk --db center.db child show --help
childcaredesk --db center.db link-guardian --help
```

New children start on the waitlist with no group. Link at least one
guardian, mark the primary guardian, and set pickup authorization
carefully — check-out is only allowed to a linked guardian whose
pickup flag is on. Record allergies and medical notes in the child's
fields so they are visible wherever the child is shown.

## Waitlist and enrollment

```text
childcaredesk --db center.db waitlist add --help
childcaredesk --db center.db waitlist list
childcaredesk --db center.db waitlist promote --help
childcaredesk --db center.db enroll --help
childcaredesk --db center.db withdraw --help
```

Enrollment checks, all at once: the child is on the waitlist (or
previously withdrawn), the group is active, the child's age in
completed months on the enrollment date fits the group's age range,
and the group is below capacity. If any check fails, nothing
changes and the error says why. You can attach a tuition plan at
enrollment, or later with `assign-plan` (plans for one child cannot
overlap). Open waitlist rows for the child are marked accepted
automatically.

Waitlist offers carry an expiry date; expired offers can be swept in
bulk, and `waitlist promote` enrolls a child into their desired
group under the same rules as direct enrollment.

## Daily attendance and check-out

```text
childcaredesk --db center.db attendance record --help
childcaredesk --db center.db attendance list
childcaredesk --db center.db attendance check-out --help
```

- One record per child per day.
- `present` requires a check-in time; `absent`, `sick`, and
  `vacation` must not have one.
- Check-out must be after check-in and names the picking-up guardian,
  who must be authorized for that child.
- Pickups after closing time plus grace minutes accrue a late fee
  per started 15-minute block. The fee can be turned into a charge
  once per attendance date (description `Late pickup YYYY-MM-DD`);
  charging it twice is blocked.

The web interface (below) is the fastest way to check children out
at the door.

## Billing: charges, monthly tuition, payments

```text
childcaredesk --db center.db bill-month 2026-09 --due 2026-09-05
childcaredesk --db center.db charge list
childcaredesk --db center.db charge add --help
childcaredesk --db center.db pay --help
```

- `bill-month PERIOD --due DATE` creates one tuition charge for every
  enrolled child whose plan covers any day of the period. Children
  without a covering plan, and children already billed for the
  period, are skipped and reported. Running it again is safe — it
  creates nothing new.
- **Sibling discount:** among siblings actually billed in a run
  (sharing a primary guardian, ordered by child id), the first billed
  sibling pays full price and each later billed sibling gets their own
  plan's sibling discount. A sibling skipped in that run (no covering
  plan, an inactive plan, or already billed) does not take the
  full-price slot. Inactive tuition plans never bill new months; those
  children are skipped and reported.
- `charge add` covers registration, meals, activities, late fees,
  and other one-off charges. Discounts cannot exceed the amount; tax
  (from `tax_bp`) applies to the discounted amount.
- `pay` records a payment against a charge. Overpaying is blocked.
  Partial payments move the charge to partially paid; paying the
  balance marks it paid.
- Mistakes: a payment can be voided (the charge balance recomputes),
  and a charge with no payments can be voided. A charge that has
  payments cannot be voided — void the payments first.

## Incidents, documents, and daily notes

```text
childcaredesk --db center.db incident add --help
childcaredesk --db center.db incident list
childcaredesk --db center.db document add --help
childcaredesk --db center.db document list
childcaredesk --db center.db note add --help
childcaredesk --db center.db note list
```

Record incidents with type, severity, what happened, action taken,
and whether the guardian was notified. Track immunization records,
medical forms, and consent documents with expiry dates; the
dashboard and expiry report warn before they lapse. Daily notes hold
nap minutes, meal quality, mood, and a free-text note — saving again
for the same child and date updates the existing note.

## Reports

```text
childcaredesk --db center.db dashboard
childcaredesk --db center.db dashboard --date 2026-09-01
childcaredesk --db center.db report occupancy
childcaredesk --db center.db report ratio
childcaredesk --db center.db report arrears
childcaredesk --db center.db report billing --period 2026-09
childcaredesk --db center.db report waitlist
childcaredesk --db center.db report expiry
childcaredesk --db center.db report incidents
childcaredesk --db center.db report children
childcaredesk --db center.db report attendance
```

Some reports accept date or period arguments — check
`childcaredesk --db center.db report --help`. Highlights:

- **Dashboard** — occupancy and ratio status per group, today's
  attendance, open and overdue balances, waitlist depth, expiring
  documents/certifications, recent high-severity incidents, and
  this month's revenue.
- **Ratio** — enrolled vs. assigned active staff per group, required
  staff, and any shortfall. This reflects your configured ratio
  target and entered assignments; confirm your regulatory ratio
  separately.
- **Arrears** — overdue balances, oldest first, with days overdue and
  the primary guardian's contact details for follow-up.
- **Expiry** — documents and staff certifications expired or expiring
  within the warning window.

## Web interface

```text
childcaredesk --db center.db serve --host 127.0.0.1 --port 8772
```

If `CHILDCAREDESK_TOKEN` is set, open
`http://127.0.0.1:8772/?token=YOUR_TOKEN`. Otherwise the command
prints a ready-to-open URL with a generated token once. Pages:
dashboard, groups, children, attendance, charges, waitlist, and
reports. You can check children out, record payments, and generate
monthly tuition from the browser. Keep the server on loopback and
the token private — anyone with the token has full access. See
`SECURITY.md`.

## Export, import, and backup

```text
childcaredesk --db center.db export charges
childcaredesk --db center.db import charges charges.csv
```

`export TABLE` prints CSV for one table; `import TABLE FILE` loads
CSV back. Import requires the exact exported header and is atomic:
one bad row rejects the whole file with nothing changed. Exported
cells that could be interpreted as spreadsheet formulas are made
safe automatically.

For backup, stop the software and copy the database file somewhere
safe and encrypted. Restore by copying it back. Test your backup
before you need it.

## Troubleshooting

- **`Error: ...` and exit code 1** — the message names the rule that
  failed (capacity, age range, duplicate, overpayment, ...). Fix the
  input and retry; failed commands change nothing.
- **Demo refuses to load** — the database already has children. Use a
  fresh `--db` file for the demo.
- **Monthly billing created nothing** — check that children are
  enrolled, have a plan covering the period, and were not already
  billed for that period.
- **Check-out rejected** — the guardian must be linked to the child
  with pickup authorization, and check-out must be after check-in.
- **Web page asks for a token / 403** — open the exact printed URL
  (including `?token=...`) or set `CHILDCAREDESK_TOKEN` and use it.
- **Wrong database** — remember `--db` goes before the subcommand,
  and check `CHILDCAREDESK_DB` if results look like another center.
