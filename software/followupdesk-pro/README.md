# FollowUpDesk Pro

A local, Hebrew RTL lead and quote follow-up system for freelancers and small
businesses. Never lose a lead between inquiry, quote, and follow-up: the home
screen shows what is overdue, what is due today, what is coming up, and how
much money is sitting in your open pipeline.

Built with Python standard library only (http.server + sqlite3). No external
dependencies, no network calls, no accounts. Your data stays in one local
SQLite file on your own computer.

## Run

```bash
python3 app.py            # http://127.0.0.1:8765
python3 app.py --port 9000 --db mydata.db
python3 app.py --no-seed  # start empty, without the fictional demo clients
```

Requires Python 3.10+. On first run, four clearly fictional demo clients
(labeled דמו) are added so you can see the workflow; delete them anytime.

## Features

- Client cards: name, business, email, phone, notes
- Opportunities per client with stages: new lead, talked, quote sent, won, lost
- Next action + date on every opportunity (the core of the system), with
  one-click snooze (+1 / +3 days)
- Quote amount + sent date (auto-filled when a quote is marked sent)
- Dashboard: overdue / today / upcoming, open pipeline value, win rate
  (won ÷ (won + lost)), won value, last-backup status
- Search and filter by name/business, stage, open-only, overdue-only
- Full activity history per client (created, stage changes, snoozes, notes)
- Edit and delete with confirmation, Hebrew validation errors and empty states
- CSV export (Excel-safe Hebrew, formula-injection guarded) and CSV import
- Full JSON backup and validated restore (restore replaces all data, with
  confirmation; invalid backups are rejected before anything is touched)
- Clean Hebrew RTL interface, works on phone and desktop browsers

## Version 2.0 — think bigger

- **Lead scoring** (0–100, hot/warm/cold) from stage, amount, urgency, quote
  age and staleness — every score shows its reasons, no fake precision
- **Ranked daily action list** by score × amount (amount sqrt-damped so a big
  deal cannot swamp urgency): "who do I contact now?" in one screen
- **Hebrew follow-up templates** (WhatsApp + email, 6 variants) auto-filled
  with client name, deal title and amount; one-tap open in WhatsApp
  (wa.me link) and one-tap "log as sent" into activity history
- **Automation rules that act**: quote sent 3+ days → urgent follow-up today;
  7+ days overdue → escalate; new lead with no action → intro call tomorrow;
  stale 14+ days flagged. Applying writes real actions/dates and logs them;
  re-applying is idempotent
- **Analytics**: stage funnel with values, quote→won conversion, average deal
  size, revenue won this month (won, not invoiced/paid), stale leads,
  lost-reason breakdown
- **Tags** on clients with tag filtering; **lost reason** tracking
- **Bulk CSV validation report** before import (errors/warnings per row,
  dry-run, writes nothing)
- **Print-friendly pipeline report** (print / save as PDF)

## Tests

```bash
python3 -m unittest discover -s tests -v
```

15 tests cover CRUD + validation, stage changes + activity logging, dashboard
math (overdue/today/upcoming, pipeline, win rate), snooze, search/filter,
CSV export/import round-trip, backup/restore round-trip, demo seeding, lead
scoring, ranked daily actions, analytics, templates, automations, tags and
CSV validation.

## Honest limits

- Local only, single user. No cloud sync, no team accounts, no permissions.
- No email/WhatsApp sending and no push reminders — you open the app and the
  dashboard tells you what to do. Pair it with a daily calendar reminder.
- Not an invoicing or tax system. Quote amounts are tracking numbers only.
- Currency is shown as ₪; amounts are stored as plain numbers.
- Backups are manual downloads. Keep a copy outside this computer.

## Data

Everything lives in `followupdesk.db` (SQLite) next to `app.py`, unless you
pass `--db`. Delete the file to start over. Export CSV or JSON anytime from
the "ייבוא / גיבוי" page.

## License

All rights reserved. Commercial product — contact the author for licensing.
