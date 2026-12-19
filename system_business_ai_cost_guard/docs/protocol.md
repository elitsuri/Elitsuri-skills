# Protocol — AI Cost Guard

## Ledger schema (private file, never committed with real data)

```json
{
  "currency": "ILS",
  "projects": [{
    "id": "unique-slug", "label": "שם תצוגה", "status": "active|paused|done",
    "quoted_price_ils": 3000, "other_direct_costs_ils": 200,
    "ai_budget_ils": 300, "min_margin_pct": 40,
    "warn_pct": 70, "hard_stop_pct": 100,
    "entries": [{
      "id": "unique-in-project", "date": "YYYY-MM-DD",
      "provider": "provider-name", "category": "llm|image|video|voice|automation|other",
      "cost_ils": 42.5, "billable": false, "note": "optional, no personal data"
    }]
  }]
}
```

Rules enforced by `scripts/cost_guard.py validate` (fail-closed):
ILS only; positive quoted price and budget; `warn_pct < hard_stop_pct`;
unique project and entry ids; no future-dated entries; known categories;
no unknown fields; secret-like keys (any key containing `api_key`, `token`, `password`,
`secret`, `authorization`, `credential` or `private_key`) anywhere —
including the top level — are rejected and their values are never
printed; NaN/Infinity numbers are rejected at load and in validation.

## Formulas (shown to the owner whenever a number is quoted)

- `pct_used = spent / ai_budget × 100` (billable spend included).
- `margin_pct = (quoted − other_direct − (spent − billable)) / quoted × 100`.
- `daily_burn = spend in the last 7 days / 7`;
  `days_left = remaining / daily_burn` (only when burn > 0);
  `projected_30d_total = spent + daily_burn × 30`.
- Status: `blocked` at/above hard stop or below margin floor; `warn`
  at/above warn % or under 14 days of budget left; otherwise `ok`.
  Paused/done projects report their status and accept no spend.

## Spend gate decisions

| Decision | Exit | Meaning |
|---|---|---|
| allow | 0 | Within budget and margin floor; proceed, record actuals |
| needs_approval | 2 | Crosses warn %; owner approves this concrete spend |
| block | 3 | Crosses hard stop / margin floor / project not active |

Splitting a spend to evade the gate is prohibited. Estimates are replaced
by actual charges after the run; unreplaced estimates stay labelled.

## Cadence

Record same day · gate before >₪20 / batch / new recurring runs ·
weekly report with a decision per warn/blocked project · monthly
reconciliation against provider invoices · close-out margin review.
