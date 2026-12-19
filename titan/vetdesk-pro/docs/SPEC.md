# VetDesk Pro — Functional Specification

## Conventions

- Dates are ISO `YYYY-MM-DD`; datetimes are ISO `YYYY-MM-DDTHH:MM`
  (a space separator and optional seconds are accepted on input).
- Money is always an integer number of cents (`amount_cents`). Display
  formatting is `format_cents`, e.g. `4990 -> "49.90"`, `-105 -> "-1.05"`.
  Booleans and floats are never accepted as money.
- Text fields are trimmed, length-bounded (500 chars; notes 5000) and
  required unless stated optional.
- Failures raise one of `ValidationError` (bad input), `NotFoundError`
  (missing record) or `ConflictError` (state conflict), all subclasses of
  `VetDeskError`.

## Entities

### Owner
`id`, `name` (required), `phone`, `email`, `address`, `notes`.
An owner has many pets.

### Pet
`id`, `owner_id` (must exist), `name` (required),
`species` in {dog, cat, bird, rabbit, reptile, other}, `breed`,
`sex` in {male, female, unknown}, `birth_date`, `weight_kg` (positive),
`notes`.

### Staff
`id`, `name` (required), `role` in {vet, nurse, receptionist},
`phone`, `email`. Staff with role `vet` or `nurse` can be booked for
appointments; receptionists cannot.

### Appointment
`id`, `pet_id`, `vet_id` (staff with role vet or nurse), `starts_at`,
`ends_at`
(strictly after `starts_at`), `reason`, `notes`, `status`.

Statuses and allowed transitions:

| From | To |
|---|---|
| scheduled | checked_in, cancelled, no_show |
| checked_in | in_progress, cancelled, no_show |
| in_progress | completed, cancelled |
| completed / cancelled / no_show | (terminal) |

**Double-booking rule:** a new appointment conflicts if it overlaps
(`start < other_end and other_start < end`) an existing appointment for the
same vet whose status is active (`scheduled`, `checked_in`, `in_progress`).
Back-to-back appointments (one ends exactly when the next starts) are fine.
Cancelled/no-show/completed appointments do not block the slot.

### Vaccination
`id`, `pet_id`, `vaccine_type` in {rabies, distemper, parvo,
feline_leukemia, bordetella, other}, `given_date`, `due_date`.
`due_date` is always computed as `given_date` plus the validity in
months: an explicit `validity_months` when supplied, otherwise the
default booster interval per type (rabies 36 months, distemper 36,
parvo 36, feline_leukemia 12, bordetella 6, other 12). There is no
way to supply `due_date` directly.

### Charge
`id`, `pet_id`, `description` (required), `qty` (positive),
`unit_price_cents` (non-negative; zero allowed), `total_cents`
(= qty x unit price), `charge_date`, `voided`. Represents money the
owner owes for a service or item; voided charges are excluded from
the balance.

### Payment
`id`, `pet_id`, `amount_cents` (positive), `method` in
{cash, card, transfer, other}, `paid_date`, `note`.

**Balance:** `balance_cents(pet) = sum(non-voided charge totals) -
sum(payments)`.
Positive means the owner owes the clinic; negative means account credit.
Overpayment is allowed and shows as credit.

### Supply
`id`, `name` (required), `quantity` (non-negative integer),
`reorder_level` (non-negative integer), `unit`.
A supply is low stock when `quantity <= reorder_level`.

## Workflows

1. **Register:** add owner -> add pet(s) -> add staff.
2. **Book:** choose pet, vet, start/end, reason. Conflict -> error, nothing
   is written.
3. **Visit:** `scheduled -> checked_in -> in_progress -> completed`;
   record vaccination(s) and charge(s) during the visit.
4. **Pay:** record payment against the pet; balance drops immediately.
5. **Follow up:** vaccination-due report drives reminder calls; arrears
   report drives polite payment follow-up; low-stock report drives orders.

## Reports

- `dashboard(store, today)` — owner/pet/staff counts, appointments today,
  overdue vaccination count, low-stock count, arrears total in cents.
- `schedule(store, date)` — that day's appointments ordered by start time,
  with pet and vet names.
- `vaccination_due(store, today, within_days=30)` — vaccinations whose due
  date is on/before `today + within_days`, flagging overdue ones, ordered by
  due date.
- `arrears(store)` — pets with a positive balance, largest first, with owner.
- `low_stock(store)` — supplies at or below reorder level.

## Interfaces

- **CLI** (`vetdesk`): every workflow and report; `--db` selects the file.
- **Web UI**: server-rendered pages `/`, `/pets`, `/pet?id=`, `/schedule`,
  `/vaccinations/due`, `/arrears`, `/supplies`.
- **JSON API**: `GET /api/dashboard`, `/api/pets`, `/api/pet?id=`,
  `/api/schedule?date=`, `/api/vaccinations/due`, `/api/arrears`;
  `POST /api/appointments` (201; 409 on conflict; 400 on validation),
  `POST /api/appointments/status`, `POST /api/payments` (201).
- **CSV**: import/export of core records; exported cells are neutralized
  against spreadsheet formula injection (leading `= + - @` tab/CR prefixed
  with a single quote).

## Bounds

Amounts are capped at 10^12 cents; ids are positive integers; web request
bodies are capped at 64 KiB. Out-of-bound input is a `ValidationError`,
never a crash or a silent truncation.
