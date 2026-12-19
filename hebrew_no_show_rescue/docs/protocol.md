# Protocol — ledger schema and operating rules

## Ledger (one private JSON per business)

```json
{
  "business_slug": "demo-clinic",
  "appointments": [{
    "id": "a1",                  // internal slug, unique
    "service": "checkup",        // service slug
    "starts_at": "2026-12-20T10:00",   // business local time, ISO
    "booked_at": "2026-12-01T09:00",
    "duration_min": 45,
    "value_ils": 350,            // slot value, for recovered-value math
    "status": "booked",          // booked|confirmed|completed|no_show|
                                 // cancelled|cancelled_late
    "consent": true,             // consented to direct messages
    "opted_out": false,
    "reminders_sent": 0,         // increment after each real send
    "stages_sent": [],           // append stage name after each send;
                                 // source of truth against duplicates
    "first_visit": true,
    "previous_no_shows": 1,
    "recovered": false           // true if this slot was refilled
  }],
  "waitlist": [{
    "id": "w1",
    "service": "checkup",        // or "any"
    "duration_min": 45,
    "consent": true,
    "opted_out": false,
    "waiting_since": "2026-12-12",
    "min_notice_hours": 4,
    "offers_sent": 0,            // +1 per offer; 3 unanswered = owner review
    "last_offer_slot": null,     // slot id of the latest offer
    "declined_slots": [],        // slot ids already declined/timed out
    "time_window": ["09:00", "13:00"]   // optional
  }]
}
```

Forbidden anywhere in the ledger: names, phone numbers, emails,
addresses, ID numbers, secrets. The validator rejects PII-like keys
and values and never echoes the value. Map slugs to real customers
only inside the business's own booking system.

## Status meanings

- `booked` — in the diary, not yet confirmed by the customer.
- `confirmed` — customer confirmed (reply, tap, call).
- `completed` / `no_show` / `cancelled_late` — resolved; these three
  are the denominator of the monthly rates. `cancelled_late` means
  cancelled inside the business's refill window (default: under 24h).
- `cancelled` — cancelled early enough to refill; excluded from the
  rate denominator, eligible for backfill while still in the future.

## Daily rhythm

1. Every 2–3 hours during business hours (first run after 08:00):
   run `plan`. Send `send_now` in order (highest risk first), append
   the stage to `stages_sent`, increment `reminders_sent`, record
   replies (`confirmed`, reschedule, cancel). A morning-only run
   misses the directions stage for afternoon appointments.
2. `at_risk` (score ≥55, within 72h): owner decides — personal call,
   earlier confirmation ask, or warm up the top waitlist person.
   Never tell the customer a score exists.
3. On any cancellation: run `backfill`, offer to the first person
   only, 30-minute expiry (never past slot start), then the next.
   Record `offers_sent`/`last_offer_slot` after sending and
   `declined_slots` on no/timeout so reruns advance the queue.
   Book only on explicit yes. Mark the NEW refilled appointment
   `recovered: true` (counts once completed).
4. End of day: update statuses honestly. A no-show recorded as
   `cancelled` to flatter the rate destroys the only number that
   matters.
5. Monthly: `report` + `templates/monthly-report-he.md`. Rates with
   denominators, recovered value, one process fix for next month.

## Deposit / cancellation policy

Optional and owner-owned. If used: stated once at booking, neutral
wording (`templates/deposit-policy-he.md`), amounts and windows set by
the owner after checking consumer-protection law and their terms.
The reminder flow never threatens a charge. First no-show from an
otherwise good customer: polite rebook offer, no penalty talk.
Repeat no-shows: the owner may require prepayment for future bookings
— a human decision, communicated privately and politely, never by
the automation and never publicly.

## Failure modes this protocol prevents

- Reminder spam → opt-outs and ignored messages (cap 3, quiet hours).
- Waitlist blast → many disappointed customers for one slot
  (one offer at a time, expiry, queue).
- Auto-booking on silence → double-bookings and angry customers
  (explicit yes only).
- Flattered metrics → wrong decisions (denominators, small-sample
  warning, honest statuses).
- PII in a shared ledger/repo → privacy breach (slug-only schema,
  validator, real ledger never in Git).
