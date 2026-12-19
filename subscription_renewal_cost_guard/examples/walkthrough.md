# Walkthrough

## A healthy inventory (exit 0)

```bash
python3 scripts/subscription_guard.py check examples/inventory-healthy.json --as-of 2026-12-19
```

CRM at USD 120/month plus annual hosting (USD 1,200/year = USD
100/month): USD 220/month total, inside the USD 500 budget, owners
assigned, renewals months away. Verdict: PASS.

## An at-risk inventory (exit 3)

```bash
python3 scripts/subscription_guard.py check examples/inventory-at-risk.json --as-of 2026-12-19
```

Three breaking, five warning. The design tool renews 2026-12-28 but its
14-day notice period made 2026-12-14 the cancel-by date — already
missed, so the USD 600 annual charge is locked in; it also has no
owner, rose 50% in price, and wastes about USD 37.50/month on 15
unused seats. A second design tool's trial converts in 5 days.
Analytics has not been used since June but still bills USD 99/month.

## The plan

```bash
python3 scripts/subscription_guard.py plan examples/inventory-at-risk.json --as-of 2026-12-19
```

Decisions ordered by cancel-by date — the date that actually matters —
with monthly equivalents so annual and monthly plans compare fairly.
