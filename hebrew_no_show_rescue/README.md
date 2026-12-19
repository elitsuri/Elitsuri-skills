# Hebrew No-Show Rescue

Cut appointment no-shows for a local business that lives by its diary
(clinic, salon, studio, garage, tutor, consultant): explainable risk
scoring, a 3-stage reminder plan (72h value / 24h confirm / 3h
directions) behind a hard consent, quiet-hours and anti-spam gate,
one-at-a-time waitlist backfill for freed slots, and honest monthly
no-show rates with denominators.

The tool never sends anything itself and never auto-books anyone: a
waitlist offer becomes a booking only on an explicit "yes". No deposit
threats, no show-up incentives, no waitlist blasts, max 3 reminders per
appointment, no direct messages 21:00–08:00.

## Quick start

```bash
python3 scripts/no_show_rescue.py validate examples/ledger.example.json
python3 scripts/no_show_rescue.py plan examples/ledger.example.json --as-of 2026-12-19T09:00
python3 scripts/no_show_rescue.py backfill examples/ledger.example.json a3 --as-of 2026-12-19T09:00
python3 scripts/no_show_rescue.py report examples/ledger.example.json --month 2026-12 --as-of 2026-12-19T09:00
python3 -m unittest discover -s tests -v
```

Exit codes: 0 ok, 2 invalid ledger / bad request, 3 gate block,
at-risk appointments present, or unconfirmed appointments within 24h.

See `SKILL.md` for the protocol, `docs/protocol.md` for the ledger
schema, `templates/` for Hebrew message templates and `README.he.md`
for the Hebrew explainer. All example data is fictional; a real ledger
holds internal slugs only and never goes to Git.
