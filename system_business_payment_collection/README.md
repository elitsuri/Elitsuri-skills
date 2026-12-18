# System Business Payment Collection

Track payment requests after the sale — deposit, milestone, final
balance, tutoring bundles — prepare polite graded Hebrew reminders,
freeze on dispute or cancellation, and measure money actually
collected against the monthly target.

- `SKILL.md` — the skill definition an agent loads.
- `scripts/payment_tracker.py` — local tracker: status/balance,
  reminder ladder with anti-spam gaps, per-currency summary, honest
  metrics. No network, never sends anything.
- `docs/protocol.md` — agreed price → record → remind → freeze →
  acknowledge → monthly report.
- `docs/reminder-ladder.he.md` — the four Hebrew reminder levels.
- `templates/` — Hebrew payment request, reminders, receipt
  acknowledgement and dispute log.
- `examples/payments.example.json` — fictional records, aliases only.
- `tests/` — unit tests: boundaries, partials, anti-spam, disputes,
  currency separation, metrics.

Run: `python3 scripts/payment_tracker.py summary examples/payments.example.json`,
`... reminders examples/payments.example.json --today 2026-12-18`,
`... metrics examples/payments.example.json --month 2026-12 --target 5000`.

Anonymous System Business only; no invented VAT, interest, fees or
legal threats; every send needs human approval. MIT, see `LICENSE`.
Hebrew explanation: `README.he.md`.
