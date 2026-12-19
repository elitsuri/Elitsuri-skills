# Protocol — ledger schema and operating rules

## Ledger JSON

```json
{
  "business_alias": "demo-clinic",
  "reviews": [{
    "id": "r1", "date": "2026-12-10", "rating": 5, "source": "google",
    "responded": true, "response_date": "2026-12-10",
    "themes": ["service"], "status": "responded"
  }],
  "requests": [{
    "id": "q1", "date": "2026-12-11", "channel": "whatsapp",
    "consent": true, "outcome": "reviewed"
  }]
}
```

- `source`: `google` | `facebook` | `other`.
- `status`: `open` | `responded` | `escalated` | `resolved` | `flagged_fake`.
- `channel`: `whatsapp` | `sms` | `email` | `in_person` | `qr`.
- `outcome`: `sent` | `reviewed` | `declined` | `no_response` | `complained`.
- `themes`: short lowercase slugs, agreed per business, kept stable so
  month-over-month comparison means something.
- Unknown fields are rejected; phone/email/name/address/secret-like
  fields are rejected without echoing values (fail-closed). IDs are
  internal slugs — never a customer identifier.
- Duplicate review/request IDs are rejected (double counting).

## Exit codes

- `report`: 0 clean, 3 = overdue negative reviews exist (unresponded
  1–2★, age ≥ 2 days, not resolved/flagged), 2 = invalid ledger/usage.
- `check-request`: 0 allow, 3 block with reasons, 2 usage error.

## Cadence

- Daily (or each business day): check for new reviews; draft replies;
  owner approves negative replies verbatim before publishing.
- Weekly: run `report`; clear `unresponded_ids`; check request volume
  vs completed services (ask rate is the lever, not wording tricks).
- Monthly: `report --month YYYY-MM` themed report (without `--month`
  the report is cumulative to `--as-of`); + one operations fix per recurring negative
  theme (3+ mentions), with owner and date; compare ask rate, response
  rate and conversion with denominators, never rating alone.

## Escalation

- Review alleging safety/legal/medical harm: owner handles personally,
  same day; public reply stays short and moves offline; no facts are
  admitted or denied publicly before checking.
- Suspected fake review: collect evidence (no matching visit, pattern
  across competitors), report via the platform flow, mark
  `flagged_fake`, and keep operating — do not retaliate.
- A `complained` request outcome: stop asking that customer permanently
  and review the wording/channel before the next batch.
