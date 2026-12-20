# SpaDesk Pro

Local-first spa & wellness center management for a single business.
Clients, therapists, treatment rooms, services, packages, appointments,
waitlists, retail, gift cards, invoices, payroll and reports — in one
SQLite file on your own computer. No account, no cloud, no subscription.

**Requirements:** Python 3.11 or newer. Nothing else: SpaDesk Pro uses
only the Python standard library and works fully offline.

## Quick start

Windows: double-click `install.bat` once, then `run.bat` to open the
dashboard at <http://127.0.0.1:8765/>.

Any platform:

```bash
python3 launcher.py seed-demo        # load fictional demo data
python3 launcher.py report summary   # JSON summary
python3 launcher.py serve            # read-only dashboard
```

Your data lives in `spadesk.db` next to the program (override with
`--db PATH`). Back it up with `python3 launcher.py backup backup.json`
or by copying the file while the program is closed.

## What it manages

- **Clients** — contact details, status, health flags (hypertension,
  diabetes, recent surgery, …), allergies, pregnancy flag, intake/
  consent form signed date and expiry, emergency contact.
- **Therapists** — specialties, certifications with expiry dates,
  weekly availability windows, per-treatment fee and revenue-share
  percentage for payroll.
- **Treatment rooms** — massage, facial, wet, hammam, sauna and
  couples rooms, each with capacity and an active switch.
- **Services & add-ons** — duration, cleanup buffer, net price, credit
  cost, required specialty/certification, required room type,
  contraindicated health flags, couples/prenatal/heat/deep-pressure
  markers. Add-ons carry allergen tags and extra minutes.
- **Safety rules, enforced at booking and re-checked at check-in** —
  a treatment only books into a room of the required type; heat
  treatments (sauna/hammam rooms are always heat) are refused for
  pregnant clients and clients flagged with hypertension, heart
  condition or fever/infection; deep-pressure work is refused for
  pregnancy, osteoporosis, blood thinners and recent surgery (plus
  any contraindications you list on the service); prenatal massage
  requires a pregnant client *and* a therapist whose prenatal
  certification (exact cert type, or a certificate named for it)
  is issued and unexpired on the treatment date; couples treatments
  require a couples room and two different therapists, booked
  atomically; add-ons containing either client's allergens are
  refused; expired consent forms block booking (can be switched
  off in settings).
- **Packages / memberships** — credit packs with validity and freeze
  allowance; introductory plans can be marked one-per-client. Every
  credit movement is a ledger entry (grant, consume, refund, expire,
  forfeit, adjust); balances can never go negative; credits are spent
  earliest-expiring first; freezing pauses the expiry clock up to
  the allowance (whole elapsed days). A package with credits
  reserved by upcoming appointments cannot be cancelled until those
  appointments are dealt with, and buying an already-expired
  package is refused.
- **Appointments** — conflict-safe across therapist, room and client,
  including cleanup buffers. Check-in window, completion, and a
  cancellation/no-show policy: free cancellation window, late fee,
  no-show fee, spa-initiated and excused cancellations refund in
  full (credits and money; gift-card money returns to the card).
- **Waitlist** — ordered promotion when a slot frees up, skipping
  entries that are not eligible for that slot (they keep waiting).
- **Retail** — products with stock and low-stock thresholds; sales
  decrement stock and invoice atomically.
- **Gift cards** — issue, redeem against invoices, expire, cancel.
  Balances never go negative, every movement is ledgered, and cards
  are held as a liability, not counted as revenue until redeemed.
- **Money** — integer cents everywhere, prices net of tax, configurable
  VAT rate (`tax_rate_bps`) with exact round-half-up. Partial payments,
  overpayment refusal, refunds capped at what was actually paid by
  that same method (gift-card refunds restore the card, never above
  its initial value; money from a since-cancelled card refunds in
  cash; a refund into an expired card revives it with extended
  expiry), void and write-off, arrears aging.
- **Payroll** — per completed treatment: therapist fee plus revenue
  share of the service price, at the rates snapshotted when the
  treatment completed (later rate changes never rewrite history);
  couples treatments split the price between the two therapists.
- **Reports** — summary, revenue by kind, arrears, room/therapist
  utilization, appointment outcomes and no-show rate, package credit
  liability, gift-card liability, expiring consents/certifications/
  packages/gift cards, retail, payroll, per-client statements.
- **Import/export** — CSV per table (formula-injection neutralized,
  all-or-nothing import) and full JSON backup/restore with shape,
  foreign-key and domain validation.
- **Dashboard** — read-only, localhost only, no external assets:
  `/`, `/api/summary`, `/api/appointments`, `/api/waitlist`.

## Command line

Every command prints JSON. Global options: `--db PATH` and
`--now 2026-02-02T09:00:00` (clock override, handy for scripts).

```bash
python3 launcher.py settings --set tax_rate_bps=1700 --set spa_name="Lotus Spa"
python3 launcher.py add-client "Dana Levi" --email dana@example.com \
    --consent-signed-on 2026-01-05 --consent-expires-on 2028-12-31
python3 launcher.py add-therapist "Maya Levi" --specialties swedish,deep_tissue \
    --availability '{"monday":[["08:00","20:00"]]}' \
    --per-treatment-fee-cents 9000 --revenue-share-bps 1000
python3 launcher.py add-room "Lotus Room" massage
python3 launcher.py add-service "Swedish Massage 60" \
    --duration-minutes 60 --buffer-minutes 15 --price-cents 28000 \
    --required-specialty swedish --room-type massage
python3 launcher.py book 1 1 1 1 2026-02-03T10:00:00 --use-credit
python3 launcher.py pay 3 --method card
python3 launcher.py report payroll --from-dt 2026-02-01T00:00:00 \
    --to-dt 2026-03-01T00:00:00
python3 launcher.py sweep          # expire packages/cards/waitlist
python3 launcher.py export-csv ./export
```

Run `python3 launcher.py --help` and `python3 launcher.py <command>
--help` for the full list (60+ commands).

## Policies worth knowing

- Credits are **reserved at booking**. Free/spa/excused cancellation
  refunds them; late cancellation and no-show forfeit them.
- A credit-paid appointment invoices only its add-ons; the package
  sale was already invoiced at purchase.
- Cancellation settlement voids the appointment invoice and refunds
  money paid minus any fee, allocated per payment source (each gift
  card is refunded what it paid minus the fee slice retained from
  it); the fee gets its own invoice at the original invoice's tax
  rate. A written-off invoice keeps its status.
- Gift-card issuance is not revenue. Revenue comes from invoices
  (package, appointment, retail, fee), excluding voided and
  written-off ones; reports show both invoiced revenue and revenue
  after refunds.
- A room hosts one appointment at a time regardless of capacity;
  capacity only qualifies couples rooms (needs 2+).
- Cleanup buffer may run past a therapist's availability end;
  the treatment itself may not. Treatments cannot cross midnight
  (ending exactly at midnight is fine). Check-in closes when the
  treatment ends, and completion is refused before it starts.
- CSV import inserts rows as-is (ids included) — import into a fresh
  database. JSON restore replaces all data atomically after full
  domain validation; schema v1 backups restore and upgrade.

## Development

```bash
python3 -m unittest discover -s tests   # 366 tests
```

Layout: `src/spadesk/` (`domain`, `store`, `services`, `reports`,
`io_csv`, `web`, `cli`), `tests/`, `examples/demo-data.json`,
`docs/MEETING.md`, `docs/REPORT.md`.

Optional standalone EXE on Windows: `build-exe.bat` (downloads
PyInstaller; the program itself needs no downloads).

## License

Single-business license — see `LICENSE`. Your data is yours.
