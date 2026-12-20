# Invoice Aging & Cashflow Guard

Offline, read-only audit of an accounts-receivable JSON export for
freelancers, SMBs, and agencies: who owes what (per currency, integer
cents), how overdue it really is, what cash is realistically landing in
which week, and what to chase first.

Highlights: status-vs-payments cross-checks, FIFO allocation of
unallocated payments, aging buckets with honest denominators, customer
concentration (top-1/top-3/HHI, aggregated so invoice-splitting cannot
dodge it), DSO only from supplied period credit sales (never estimated),
a weekly forecast from promises/due dates plus *user-supplied* collection
rates (never invented; overdue is never assumed to arrive next week),
broken-promise detection, a ranked chase plan with disputed invoices
frozen, stale-export and policy-weakening gates with hard floors, audited
expiring waivers that can never waive data-integrity findings, lifecycle
(paid/void/written-off) totals with a void/write-off share gate, and a
masked shareable report (every id hashed, bucketed amounts internally
consistent). No network, no API keys, no reminder sending,
no invented fees/interest/FX. Stdlib only, Python 3.10+.

```bash
python3 scripts/invoice_guard.py check examples/receivables-healthy.json    # PASS, exit 0
python3 scripts/invoice_guard.py check examples/receivables-unhealthy.json  # FAIL, exit 3
python3 scripts/invoice_guard.py chase --json receivables.json
python3 -m unittest discover -s tests
```

Exit codes: 0 PASS, 2 PASS_WITH_WARNINGS (incl. waivers), 3 FAIL,
1 input/gate/usage error (fail closed). Section commands
(`aging`/`forecast`/`chase`) exit 0 on success but always print the
verdict + findings summary. See `SKILL.md` for the overview,
`docs/protocol.md` for the full specification, and
`examples/walkthrough.md` for hand-verified arithmetic.
Template: `templates/receivables-template.json`; CI:
`templates/ci-workflow.yml`. MIT licensed (see `LICENSE`).
