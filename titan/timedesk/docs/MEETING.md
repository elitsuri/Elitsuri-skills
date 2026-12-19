# TimeDesk — Design Review Meeting Notes

Attendees: TITAN product, engineering, QA (roles, fictional review).

## Decisions

1. **Local-first, stdlib only.** The differentiator against cloud time
   trackers is that client names and work patterns never leave the
   machine. Python standard library + SQLite keeps installation to
   "have Python 3.11+" and eliminates dependency risk.
2. **One running timer.** Parallel timers invite double-billing
   mistakes. Switching is a first-class action that stops and saves
   the previous entry atomically from the user's point of view.
3. **Decimal money, documented rounding.** Entry amounts come from
   exact billable seconds; the monthly subtotal is the sum of entry
   cents; VAT is 18% of the subtotal; total = subtotal + VAT. No
   hidden re-rounding between line items and totals.
4. **Rate snapshots.** Raising a project rate must never change a
   past month's report. Entries store the rate they were billed at.
5. **Billing increments per project.** Lawyers bill in 6-minute
   units, designers often in 15; exact-seconds billing (0) remains
   available. Raw seconds are always kept for transparency.
6. **Alerts are pull-based.** No background daemon, no notifications
   infrastructure: alerts evaluate whenever the dashboard, CLI, or
   web home is opened. Simple, predictable, zero idle cost.
7. **Hebrew RTL web UI, English CLI/docs.** The operator-facing
   browser experience is Hebrew; scripting and documentation stay
   English for portability.
8. **Token-protected web UI from day one**, reusing the sibling
   products' proven pattern (env-only token, CSRF HMACs, Host
   allowlist, login throttling) rather than inventing a new scheme.
9. **PDF without dependencies.** A hand-written minimal PDF writer
   covers Latin reports; the printable HTML view is the Hebrew path.
   Revisit only if a bundled font becomes acceptable.

## Open questions / future work

- Pause/resume for the timer (currently stop/start or switch).
- Per-client currency and VAT rate for non-Israeli users.
- Invoice numbering and a "billed on" date per entry.
- Optional desktop notification hook for the long-timer alert.
- Multi-operator mode is explicitly out of scope for v1.

## Risks accepted

- Single-file SQLite means the operator owns backups; CSV export and
  the `0600` file mode mitigate, documentation calls it out.
- Pull-based alerts cannot warn a user who never opens the tool.
