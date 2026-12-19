# Protocol: Subscription Renewal & Cost Guard

## Inventory schema

```json
{
  "policy": {"monthly_budget_cents": {"USD": 50000}},
  "subscriptions": [
    {"id": "crm", "vendor": "Example CRM", "category": "crm", "owner": "ops",
     "criticality": "high", "status": "active", "amount_cents": 12000,
     "previous_amount_cents": 12000, "currency": "USD", "period": "monthly",
     "renewal_date": "2027-03-01", "notice_days": 14, "auto_renew": true,
     "seats_total": 10, "seats_used": 9, "last_used_date": "2026-12-18"}
  ]
}
```

Required: `id` (short slug, unique), `vendor`, `category`,
`amount_cents` (non-negative integer; float money is rejected),
`currency` (3-letter ISO), `period`
(`weekly|monthly|quarterly|annual`), `renewal_date` (ISO date).
Optional: `owner`, `criticality` (`low|medium|high|critical`, default
`medium`), `status` (`active|trial|paused|cancelled`, default
`active`; trials require `trial_end_date`), `previous_amount_cents`,
`notice_days` (default 0), `auto_renew` (default true), `seats_total`,
`seats_used` (must not exceed total), `last_used_date`,
`started_date`. Unknown keys are gate errors.

Monthly equivalent = `amount_cents × periods_per_year / 12` as an
exact fraction (weekly 52, monthly 12, quarterly 4, annual 1),
rounded half-up to cents only for display. Totals and budgets are
computed per currency and never mixed or converted.

Cancel-by date = `renewal_date − notice_days`. That is the decision
deadline the plan sorts by.

## Policy defaults

| Key | Default |
|---|---|
| `warn_days` | 30 |
| `critical_days` | 7 |
| `price_increase_warn_percent` | 10 |
| `unused_seat_warn_percent` | 25 |
| `require_owner` | true |
| `monthly_budget_cents` | {} (per currency) |

Policy weaker than defaults (owner requirement off, smaller windows,
higher warn thresholds) produces a `policy-weakened` warning. The
fingerprint covers policy and subscriptions, normalized for order.

## Severity table

Breaking: cancel-by passed or within `critical_days` with
auto-renew on; renewal within
`critical_days` with auto-renew on; renewal date already passed;
trial ended or ending within `critical_days` with auto-renew on; ownerless
high/critical subscription (when `require_owner`); monthly spend
over budget for a currency.

Warning: renewal or trial ending within `warn_days`; renewal within
`critical_days` without auto-renew (service may lapse); price
increase over threshold; ownerless low/medium subscription; unused
seats at/above threshold (with monthly waste); not used for 90+ days;
more than one live subscription in a category; cancelled but
`auto_renew` still true; active at zero cost; spend at 90%+ of
budget; weakened policy.

Paused subscriptions warn if they renew within `warn_days`;
cancelled ones only warn on the cancelled-but-auto-renew
inconsistency. Neither counts toward totals or budgets. Trials are
not current spend: they never break a budget and are reported as a
`trial-forecast` warning with the monthly amount if they convert.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | PASS |
| 2 | PASS_WITH_WARNINGS |
| 3 | FAIL — breaking findings (or warnings with `--fail-on-warning`) |
| 1 | Gate error — invalid inventory; fail closed |

## Operating procedure

1. Record every subscription at signup, including notice period from
   the contract and the accountable owner.
2. Run `check` weekly and `plan` in the monthly ops review; decide
   each renewal before its cancel-by date.
3. After deciding, update amount, seats, and the next renewal date;
   keep `previous_amount_cents` so price hikes stay visible.
4. Reconcile against card statements quarterly to catch subscriptions
   nobody recorded.
