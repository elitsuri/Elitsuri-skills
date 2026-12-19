---
name: hebrew_no_show_rescue
description: Cut appointment no-shows for a local business in Hebrew — explainable risk scoring, a 3-stage reminder plan behind a hard consent/quiet-hours/anti-spam gate, one-at-a-time waitlist backfill for freed slots, and honest no-show rates with denominators.
---

# Hebrew No-Show Rescue

Use this skill when a local business that lives by its diary (clinic,
salon, studio, garage, tutor, consultant) loses money to customers who
book and do not show, or cancel too late to refill the slot. It is a
sellable System Business service on its own and a natural add-on after a
website/booking automation. It complements the review engine (public
reputation) and lead follow-up (before the sale) — this skill protects
the diary after the booking.

## The hard gate: what is never done

- No direct message without the customer's consent for that channel, and
  never after an opt-out. The gate blocks both, no exceptions for "just
  one reminder".
- No messages in quiet hours (21:00–08:00 business local time). A due
  reminder is deferred to 08:00, not sent late.
- Maximum 3 reminders per appointment, ever. More is spam and trains
  customers to ignore the business.
- No deposit threats ("we will charge you if...") and no incentives for
  showing up. A deposit/cancellation policy, if the business has one, is
  stated once, neutrally, at booking time (`templates/deposit-policy-he.md`)
  — and only after the owner confirms it matches consumer law and their
  own terms. Never invent a fee.
- No waitlist blast: a freed slot is offered to ONE person at a time with
  a short expiry, then the next. Blasting ten people for one slot creates
  nine disappointed customers.
- Nobody is auto-booked. A waitlist offer becomes a booking only on the
  person's explicit "yes"; silence is a no.
- Never shame a no-show customer, never publish names, never argue.
  One polite rebook offer, then stop.

Before any direct message, run the gate:

```bash
python3 scripts/no_show_rescue.py check-message --consent \
  --reminders-sent 1 --at 2026-12-19T09:00
# exit 0 = allow, exit 3 = block (reasons printed)
# pass --opted-out / --deposit-threat / --incentive honestly when true
```

## Risk first, reminders second

`plan` scores every active appointment 0–100 with named reasons
(first visit, previous no-shows, booked far ahead, not yet confirmed,
no reminder inside 48h, prime evening slot). High-risk (≥55) inside
72 hours is flagged `at_risk` and the plan exits 3 — those get the
owner's eyes, not just another automated message: a personal call from
the business, an earlier confirmation ask, or a waitlist person warmed
up in advance. The score is a triage aid, not a judgement of the
customer; never tell a customer their score.

## The 3-stage reminder plan

1. **72h — value** (`templates/reminder-value-he.md`): what to bring /
   how to prepare, one useful line. Only for appointments booked ahead.
2. **24h — confirm** (`templates/reminder-confirm-he.md`): one-tap
   confirm or reschedule. A reschedule at 24h is a win — the slot can
   still be refilled. Make cancelling easy; a hard-to-cancel booking
   becomes a no-show.
3. **3h — directions** (`templates/reminder-directions-he.md`): address,
   parking, "running late? reply here". Short.

`python3 scripts/no_show_rescue.py plan <ledger> --as-of <ISO>` returns
`send_now` (sorted by risk), `deferred_or_blocked` with reasons, and
`at_risk`. Stages already sent are never resent: after each real send
append the stage name to the appointment's `stages_sent` list and
increment `reminders_sent`. `stages_sent` is the source of truth — a
late booking whose first reminder is `confirm_24h` must not get it
twice just because the count is 1. Stage names are nominal (the
confirm stage may go out up to 48h ahead), so templates always name
the actual day and date, never "tomorrow"/"today". Run `plan` every
2–3 hours during business hours, not only in the morning, or the
directions stage (0.5–6h ahead) is missed for afternoon slots.

## Waitlist backfill (the rescue)

When a slot frees (cancelled / late-cancel / no-show for a future slot):

```bash
python3 scripts/no_show_rescue.py backfill <ledger> <appointment_id> \
  --as-of <ISO>
```

Ranking: consent is mandatory, service must match (or `any`), the
person's needed duration must fit the slot, their minimum notice and
optional time window must fit; then waiting time, exact duration fit
and exact service decide. Excluded people are listed with the reason.
The offer (`templates/waitlist-offer-he.md`) goes to the first person
only, expires in 30 minutes by default (never past the slot start),
then moves to the next in `queued`. After sending an offer, record
`offers_sent` +1 and `last_offer_slot` on that waitlist entry, and add
the slot to `declined_slots` on a no/timeout — a rerun then moves to
the next person instead of re-offering. After 3 unanswered offers a
person is excluded pending owner review. Mark the NEW refilled
appointment `recovered: true`; it counts as a rescued slot in the
report once completed (booked ones are reported separately).

## Ledger and privacy

One private JSON ledger per business (schema in `docs/protocol.md`,
fictional example in `examples/ledger.example.json`). IDs are internal
slugs; the validator rejects phone/email/name/address/secret-like
fields and values without echoing them. Customer names and numbers
stay in the business's own booking system — this ledger stores service,
times, status, consent flags and counts only. A real ledger never
goes to Git.

## Monthly report (honest denominators)

`templates/monthly-report-he.md` + `report <ledger> --month YYYY-MM
--as-of <ISO>`: no-show and late-cancel rates always as "3 of 41
(7.3%)", recovered slots and their value in ILS, reminder coverage of
resolved appointments, and unconfirmed appointments inside 24h (exit 3
until handled). Under 20 resolved appointments the tool flags
`small_sample_warning` — say the rate is unstable instead of
celebrating or panicking. Never promise a no-show target ("we'll halve
it"); promise the process: risk triage, 3-stage reminders, backfill.
