# LawDesk Pro

Local law-office management for small Israeli practices: clients, matters,
court deadlines and hearings, billable time, charges with VAT, payments,
arrears and a client trust account — in one SQLite file on your own machine.

LawDesk Pro is written in Python 3.11+ using **only the standard library**.
Nothing to install from the network, no account, no subscription, no
telemetry. Money is integer agorot everywhere, so balances never drift from
floating-point rounding. The web UI and CLI output are Hebrew RTL; all
documentation is English.

## Features

- **Clients and conflict check** — duplicate ID-number guard, plus a basic
  conflict-of-interest scan against existing clients and opposing parties.
- **Matters** — area (civil, family, criminal, real estate, labor,
  commercial, tax, administrative, inheritance), court, case number,
  opposing party, responsible attorney, hourly rate, lifecycle
  `open -> active -> on_hold -> closed -> archived`. Archiving is blocked
  while deadlines are still pending.
- **Deadlines and hearings** — filing/response/hearing/meeting deadlines
  with priority, overdue and upcoming reports, and hearing-conflict
  detection per attorney (overlapping hearings are rejected).
- **Billable time** — log minutes per matter, then bill all unbilled time
  in one charge: net + 18% VAT (rate adjustable), due date, exact agorot.
  Voiding a charge returns its time entries to unbilled.
- **Charges, payments, arrears** — retainers, fees, court fees and expenses;
  per-matter balance and an arrears report sorted by open debt.
- **Trust account** — per-client deposits, withdrawals, fee transfers and
  refunds with a running statement. The balance can never go negative, and
  a trust entry tied to another client's matter is rejected.
- **CSV import/export** — clients in, clients/matters out, with a
  spreadsheet formula-injection guard on export.
- **Hebrew RTL web UI** — token-protected, bound to `127.0.0.1` by default,
  Host validation, escaped output, dashboard with overdue deadlines, open
  debt, unbilled hours and trust total. Small JSON API included.
- **Demo data** — one command seeds a fictional office (clearly labeled
  demo names) so you can explore before entering real records.

> LawDesk Pro is an office tool, not a court calendar. Always verify
> deadlines against the official court system (Net HaMishpat).

## Quick start

Requires Python 3.11 or newer. No third-party packages.

```bash
# Option A: run from the source tree
PYTHONPATH=src python3 -m lawdesk --help

# Option B: install the `lawdesk` command
pip install .
lawdesk --help
```

### Try the demo

```bash
lawdesk demo
lawdesk dashboard
lawdesk deadlines --days 14
lawdesk arrears
lawdesk serve            # Hebrew web UI, prints a token URL
```

### Everyday flow

```bash
lawdesk conflict-check "Yossi Cohen"
lawdesk add-client "Dana Levi" --phone 050-1234567
lawdesk add-matter 1 "Tort claim" --area civil --court "Tel Aviv Magistrate" \
    --case-number 12345-01-26 --attorney "Adv. Example" --hourly-rate 450
lawdesk add-deadline 1 "Evidence hearing" 2026-12-22T09:30 \
    --kind hearing --duration 120 --priority critical
lawdesk log-time 1 90 "Client preparation meeting"
lawdesk bill-time 1
lawdesk add-payment 1 1000 --method bank_transfer --reference TX-1
lawdesk balance 1
lawdesk trust 1 deposit 5000 --matter-id 1
lawdesk trust-balance 1
```

## Data and privacy

- Default database: `~/.lawdesk/lawdesk.db` (override with `--db` or
  `LAWDESK_DB`). Back it up like any office file (stop the app first, or
  copy the `-wal` file too); CSV export is built in.
- The web UI binds to localhost and requires a token
  (`LAWDESK_TOKEN` or `--token`; a random one is generated otherwise).
  Do not expose it to the internet without a reverse proxy and TLS.
- No network calls, no analytics, no third-party dependencies.

## Windows

Unzip the release, run `install.bat` (uses pip), then `run.bat`. Running from source needs no downloads at all. Optional
`build-exe.bat` produces a standalone `dist\lawdesk-pro.exe` with
PyInstaller on a Windows machine with Python.

## Tests

```bash
python3 -m unittest discover -s tests -v
# or, with pytest installed:
python3 -m pytest
```

## License

MIT — see `LICENSE`.
