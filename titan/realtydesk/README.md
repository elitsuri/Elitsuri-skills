# RealtyDesk

Client and property tracking for Israeli real-estate agents — local-first,
Python 3.11+ standard library only, no network calls, no accounts, no
telemetry. Your client list stays in one SQLite file on your own computer.

## What it does

- **Clients**: buyers and renters with budget, wanted areas, room range,
  requirements (parking, elevator, balcony, mamad, and more), pipeline
  status (`new -> in_talks -> viewed -> negotiating -> closed`), and a
  follow-up date.
- **Properties**: address, area/city, sale or rent, price, rooms, floor,
  owner name and phone, features, and status (active/sold/rented/archived).
- **Automatic two-way matching**: add a property and instantly see matching
  clients; add a client and instantly see matching properties. Every match
  has a 0-100 score and plain-Hebrew reasons (and warnings, e.g. slightly
  over budget).
- **"Who do I call back today?"**: overdue and due-today follow-ups in one
  list, oldest first, negotiating clients first within a day.
- **Ready-to-send WhatsApp text** per match — generated text only. RealtyDesk
  never sends messages; you review, copy, and send from your own WhatsApp.
- **Dashboard**: pipeline counts, active listings, match coverage, overdue
  follow-ups.
- **CSV export/import** for clients and properties (Excel-friendly UTF-8).
- **Two interfaces**: a full CLI and a Hebrew RTL local web UI protected by
  an access token.

## Quick start

```bash
python -m pip install .
realtydesk --db office.db init
realtydesk --db office.db seed-demo     # clearly fictional demo data
realtydesk --db office.db dashboard
realtydesk --db office.db due
realtydesk --db office.db matches --whatsapp
realtydesk --db office.db serve --port 8765   # Hebrew RTL web UI
```

Without installing: `PYTHONPATH=src python -m realtydesk --db office.db dashboard`

## Everyday commands

```bash
realtydesk add-client --name "Dana Levi" --phone 050-1234567 --kind buyer   --budget-max 2400000 --areas "Ramat Gan,Givatayim" --rooms-min 4   --requirements parking,elevator --follow-up 2026-12-25
realtydesk add-property --address "Herzl 10" --city "Ramat Gan"   --price 2290000 --rooms 4 --floor 3 --owner-name "Owner"   --owner-phone 050-7654321 --features parking,elevator,balcony
realtydesk list-clients --status negotiating
realtydesk set-client-status 3 viewed
realtydesk set-follow-up 3 2026-12-28
realtydesk whatsapp --client 3 --property 7
realtydesk export --clients clients.csv --properties properties.csv
realtydesk import --clients clients.csv
realtydesk report --out report.txt
```

## Privacy

Everything is local. The web UI binds to `127.0.0.1` by default and requires
an access token (see `docs/SECURITY.md`). Demo data uses invented names and
`050-0000xxx` numbers and is labeled as fictional in every record.

## Development

```bash
make test        # full unittest suite (157 tests)
make demo        # seed a demo database and print the dashboard
```

Documentation: `docs/PRD.md`, `docs/SPEC.md`, `docs/ARCHITECTURE.md`,
`docs/SECURITY.md`, `docs/USER_GUIDE.md`, `docs/MEETING.md`, `docs/REPORT.md`.

License: MIT. Built by TITAN Software Labs.
