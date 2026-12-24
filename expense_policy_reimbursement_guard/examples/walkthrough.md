# Walkthrough

Both examples are evaluated at a pinned instant so results reproduce:

```bash
python3 scripts/expense_guard.py check examples/healthy.json \
    --now 2026-12-20T12:00:00+00:00
python3 scripts/expense_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00+00:00
```

## Healthy → PASS (exit 0)

Three employees, three USD reports, eight expenses. Report 1 was
approved by the manager and reimbursed for exactly its recomputed
total (23,700c: meals + lodging + transport) with a unique payment
reference. Report 2 includes mileage recomputed exactly
(100 km x 65c = 6,500c, odometer agrees, not a commute). Report 3 is a
conference claim approved by a level-1 approver, sufficient under the
approval tiers for its total. Receipts cover every expense above the
2,500c threshold (6/6; mileage is exempt and recomputed instead),
category caps hold, declared report/category/summary totals all match
recomputation, and no employee dominates spend. The only skipped
check is waivers (none in the export) — skipped is reported, never
silently passed.

## Breaking → FAIL (exit 1)

The healthy export plus a pile of violations: attempted policy
weakening (receipt threshold clamped) plus an unknown embedded policy
field; an exact duplicate expense reusing the same receipt id and
hash; personal and restricted alcohol expenses on a weekend; two
same-merchant purchases inside three days summing over the approval
threshold while each stays below it (`split-transaction`); a restricted
entertainment expense with no attendees, purpose, or receipt; a meals
expense over the daily cap with a non-itemized receipt whose amount
and date both mismatch; a future-dated flight; expenses dated after
their report was submitted; declared totals and summary disagreeing
with recomputation (unwaivable integrity failures); reimbursement no
longer matching the report total; a self-approval; an employee with
no reports; and a self-approved filler-reason waiver trying to waive
an integrity finding. The remediation plan orders fixes by money at
risk, descending.

Try `--format json`, `--format md`, and `--masked` (employee/report/
expense ids, names, merchants, receipt and payment refs, and unknown
fields become `redacted-N`; amounts, currencies, categories, and rule
ids stay) on either example.
