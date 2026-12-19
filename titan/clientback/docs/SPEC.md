# ClientBack — Functional Specification

## Data model

### Client
| Field | Type | Rules |
|---|---|---|
| id | integer | auto-assigned |
| name | text | required, ≤100 chars, no control characters |
| phone | text | optional; 7–15 digits, spaces/dashes, optional `+` |
| birthday | date | optional; 1900-01-01..today |

### Visit
| Field | Type | Rules |
|---|---|---|
| id | integer | auto-assigned |
| client_id | integer | must reference an existing client |
| day | date | 2000-01-01..today (no future visits) |
| treatment | text | required, ≤100 chars |
| amount | money | ≥0, at most 2 decimals, stored as integer cents |

### MessageLog
| Field | Type | Rules |
|---|---|---|
| id | integer | auto-assigned |
| client_id | integer | must reference an existing client |
| kind | enum | `winback` or `birthday` |
| sent_day | date | day the owner marked it sent |
| text | text | the exact text that was sent |

Deleting a client cascades to her visits and messages.

## Rhythm computation

- Gaps: positive day differences between consecutive visits
  (same-day visits contribute no gap).
- Typical interval: median gap, rounded, minimum 1. Undefined with
  fewer than two visits on different days.
- Expected next visit: last visit date + typical interval.
- Overdue days: today − expected date.
- Overdue ratio: days since last visit ÷ typical interval.
- Status:
  - `new` — no interval yet (0–1 visits); never on the due list.
  - `active` — expected date more than grace days away.
  - `due_soon` — within ±grace days of the expected date.
  - `overdue` — at least grace days late.
  - `lapsed` — absent at least 2× her interval.
- Grace days default: 3 (`--grace-days`).

## Due (win-back) list

Includes clients whose status is `overdue` or `lapsed`, excluding
clients with a `winback` message marked sent within the cooldown
(default 30 days, `--cooldown-days`, `--include-messaged` to show
anyway). Sorted by overdue ratio descending, then overdue days,
then name. Each entry carries a generated Hebrew message using the
client's first name and her most recent treatment; templates rotate
deterministically by client id.

## Birthdays

Next occurrence of each birthday (29 Feb → 28 Feb in non-leap
years). Listed when within the window (default 7 days, inclusive),
sorted by days until, with turning age, greeting text, and an
"already greeted" flag if a birthday message was marked sent within
the last 60 days.

## Mark as sent

Records kind, date, and text (generated if not supplied). Refuses a
second message of the same kind for the same client inside the
cooldown unless forced. This is the dedup guarantee: the due list
and the mark-sent guard use the same cooldown rule.

## Statistics

- Return: a visit 0–30 days after a marked-sent message. Return
  rate = distinct clients returned ÷ distinct clients messaged.
- Most loyal: by visit count, then total spent; top 10 by default.
- Revenue by treatment (calendar month): visit count, total,
  average ticket. Money is integer cents end to end.
- Dashboard: clients, visits, due today, birthdays this week,
  messages sent, clients returned + rate, this month's visits and
  revenue.

## Interfaces

### CLI
`python -m clientback --db PATH <command>` — see README command
table. Read commands support `--json` and `--today YYYY-MM-DD`.
Errors print `Error: ...` to stderr and exit 1.

### Web UI
Hebrew RTL pages: `/` dashboard, `/due`, `/birthdays`, `/clients`,
`/client?id=N`, `/report`, `/login`. Forms: add client, add visit,
mark sent, logout. Token auth, CSRF, host allowlist — see
SECURITY.md.

### CSV
Export writes `clients.csv`, `visits.csv`, `messages.csv`
(UTF-8 with BOM for spreadsheet compatibility). Import validates
every row, preserves ids when present, and reports the file and
line of the first bad row.

## Demo seed

Eight fictional clients (`050-0000001`…), 20 visits, 1 past win-back
message that resulted in a return. Dates are relative to the seed
day: 4 clients due, 3 birthdays this week. Refuses to run when the
database already has clients.
