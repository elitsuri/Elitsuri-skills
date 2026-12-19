---
name: subscription-renewal-cost-guard
description: Stop subscription renewals nobody decided on from charging the card — check a subscription inventory against cancel-by deadlines (renewal minus notice period), trial conversions, price hikes, unused paid seats with monthly waste math, duplicate tools per category, ownerless critical subscriptions, and per-currency monthly budgets, with exact integer-cent money math and a renewal plan ordered by decision date. Offline, read-only, no API keys, no network.
version: 1.0.0
---

# Subscription Renewal & Cost Guard

Use this skill for any business or team paying for SaaS, hosting,
tools, or memberships. Subscription waste is rarely one big charge —
it is the annual plan that auto-renewed after its 14-day cancel
window closed, the trial that converted while nobody owned it, the
20-seat plan five people use, the second tool in a category nobody
consolidated, the 50% price hike noticed a quarter later.

This skill keeps one inventory of subscriptions and checks it against
policy **before** the decision deadline, not after the charge. It
never connects to a vendor or a bank and never writes a file.

## The hard gate: what is never done

- **No float money.** Amounts are integer cents; monthly equivalents
  use exact fractions (weekly × 52/12, quarterly × 4/12, annual ÷ 12)
  and round half-up only for display. Currencies are never mixed:
  totals and budgets are per currency.
- **No ship on anything but exit 0** (or exit 2 with warnings a human
  accepted). `check` exit `0` is PASS, `2` is PASS_WITH_WARNINGS, `3`
  is FAIL (breaking findings), `1` means the gate itself failed —
  malformed inventory, unknown keys, duplicate ids, impossible dates,
  seats_used over seats_total — fail closed.
- **The cancel-by date is the deadline that matters.** A renewal in
  9 days with a 14-day notice period is already locked in; the gate
  reports `cancel-deadline-missed` as breaking, not as a reminder.
- **Weakening policy is visible.** Turning off owner requirements or
  shrinking warning windows below defaults always surfaces as a
  `policy-weakened` warning, and the fingerprint covers policy, so CI
  pinning detects silent weakening.

## The flow

```text
inventory every subscription (vendor, cost, period, renewal, notice, owner)
  -> check    weekly in CI/cron; FAIL means a charge is locked in or imminent
  -> plan     decisions ordered by cancel-by date, earliest first
  -> decide   renew, downgrade seats, consolidate duplicates, or cancel
  -> update   record the decision and the next renewal date in the inventory
```

## Commands

Offline Python 3.9+, standard library only:

```bash
S=scripts/subscription_guard.py
python3 $S check examples/inventory-healthy.json --as-of 2026-12-19   # exit 0
python3 $S check examples/inventory-at-risk.json --as-of 2026-12-19   # exit 3
python3 $S check inventory.json --json
python3 $S check inventory.json --fail-on-warning                     # strict CI
python3 $S plan inventory.json                                        # by cancel-by date
python3 $S fingerprint inventory.json                                 # canonical SHA-256
```

`--as-of` pins the evaluation date for reproducible CI and tests.
Full schema and severity table in `docs/protocol.md`, worked examples
in `examples/`, copy-ready templates in `templates/`.

## Policy (defaults, all overridable in the inventory)

- `warn_days: 30`, `critical_days: 7` — renewal/trial warning and
  critical windows.
- `price_increase_warn_percent: 10` — warn when the current amount
  exceeds `previous_amount_cents` by more than this.
- `unused_seat_warn_percent: 25` — warn at or above this share of
  unused seats, with the monthly waste amount.
- `require_owner: true` — ownerless high/critical subscriptions break
  the gate; lower criticalities warn.
- `monthly_budget_cents: {}` — per-currency monthly budget; exceeding
  it breaks the gate, reaching 90% warns.

Breaking findings: cancel deadline missed or inside the critical
window with auto-renew on,
renewal inside the critical window with auto-renew on, renewal date
already passed (stale inventory or undecided charge), trial ended (auto-renew) or ending inside the critical window
with auto-renew on, ownerless high/critical
subscription, monthly budget exceeded. Warnings cover the approach to
each, plus price hikes, unused seats, subscriptions unused for 90+
days, duplicate live tools in a category, cancelled-but-auto-renew
inconsistencies, paused subscriptions renewing soon or past renewal,
incomplete seat data, spend in a currency with no budget, trials
converting within the warn window (forecast), and zero-cost active
records.

## Limits, stated plainly

- The inventory is only as complete as its upkeep: a subscription
  nobody recorded cannot be checked. Reconcile against card/bank
  statements quarterly and record every new subscription at signup.
- Seat waste assumes cost scales linearly with seats; tiered pricing
  makes the figure an estimate, labeled "about" in the finding.
- It checks recorded dates, not vendor behavior: a vendor can change
  terms or charge early. The notice-period math only helps if the
  recorded `notice_days` matches the contract.
