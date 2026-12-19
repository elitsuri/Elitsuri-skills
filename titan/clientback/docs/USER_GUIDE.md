# ClientBack — User Guide

ClientBack helps you bring back clients who stopped coming. Every
morning it shows you who is overdue — based on each client's own
usual rhythm — with a warm message ready to copy into WhatsApp.
You send the message yourself; ClientBack never sends anything.

## Getting started

1. Install Python 3.11 or newer (python.org). Nothing else to install.
2. Unzip ClientBack, open a terminal in its folder, and run:
   - `python -m clientback --db salon.db init`
   - Try the demo first: `python -m clientback --db demo.db seed-demo`
     then `python -m clientback --db demo.db due` to see how it works
     with fictional clients.
3. Prefer clicking? Start the Hebrew web interface:
   - Set a password-like token: `CLIENTBACK_TOKEN` (16+ characters).
   - `python -m clientback --db salon.db serve`
   - Open http://127.0.0.1:8000 and log in with the token.

On Windows, the packaged version includes `install.bat` (one-time
setup) and `run.bat` (start). `launcher.py` accepts the same
commands as the CLI.

## Adding your clients

Add each client with her name, phone, and birthday if you know it:

```
python -m clientback --db salon.db add-client "Dana Levi" --phone 050-1234567 --birthday 1990-05-01
```

Then log visits as they happen — date, treatment, amount:

```
python -m clientback --db salon.db add-visit 1 "Gel nails" 180
```

Tip: to get started fast, log each regular's last 2–3 visits from
your appointment book. ClientBack needs at least two visits to learn
a client's rhythm; with one visit she is simply "new" and never
flagged.

## The morning routine (2 minutes)

```
python -m clientback --db salon.db due
python -m clientback --db salon.db birthdays
```

- **Due list:** clients who are late compared to their own rhythm —
  a nails client missing for 5 weeks, a color client missing for
  3 months. Each entry shows her usual interval, last visit, how
  overdue she is, and a ready message.
- Copy the message into WhatsApp, personalize if you like, send it
  from your own number.
- Then record it so she won't appear again for 30 days:
  `python -m clientback --db salon.db mark-sent 1`
- **Birthdays:** everyone celebrating in the next 7 days, with a
  greeting ready to send (`mark-sent ID --kind birthday` after).

In the web interface the same flow is one page: "מי להזמין חזרה
היום?" (Who to invite back today?), copy, send, tap "סימון כנשלחה".

## Seeing results

```
python -m clientback --db salon.db dashboard
python -m clientback --db salon.db report
```

- How many messaged clients actually came back within 30 days.
- Your most loyal clients (visits and total spent).
- Revenue by treatment this month, with average ticket.

## Backup and moving computers

- Copy the single `salon.db` file, or export spreadsheets:
  `python -m clientback --db salon.db export backup-folder`
- Restore: `python -m clientback --db salon.db import backup-folder`
- Your data never leaves your computer. There is no account and no
  subscription.

## Common questions

**Why isn't a client on the due list?** She has fewer than two
visits, she is not yet 3 days past her expected date, or you already
messaged her in the last 30 days. `show-client ID` explains her
status; `due --include-messaged` shows everyone overdue.

**Can it send WhatsApp messages for me?** No — by design. A personal
message from your own number works better and keeps you in control.

**I messaged someone by mistake in the system.** Marking sent only
hides her for 30 days; use `due --include-messaged` meanwhile, and
`mark-sent --force` if you need to record another message sooner.

**Amounts:** write `180` or `180.50`. Currency is whatever you use;
ClientBack just adds the numbers.
