# QuoteDesk

QuoteDesk is a local quote generator for Israeli tradespeople and
professionals - electricians, renovators, air-conditioning installers,
photographers, designers and similar one-person or small-team
businesses. It keeps a price catalog, builds numbered price quotes
with exact 18% VAT math, tracks whether each quote was sent, approved
or rejected, and lists follow-up reminders for quotes that have been
waiting too long.

**A document produced by QuoteDesk is a price quote (hatza'at mechir),
NOT a tax invoice.** It is labeled as such in the UI, the printed
document and the PDF. Issue tax invoices/receipts through your normal
accounting route.

## Highlights

- Price catalog of jobs/products (name, category, unit, ex-VAT price).
- New quote from catalog items and/or free-text lines, fractional
  quantities (2.5 hours, 3.5 meters), percent or fixed discount.
- Exact money math with `Decimal`: subtotal, discount, net before VAT,
  18% VAT (configurable), final total. Prices can be entered ex-VAT or
  VAT-included.
- Automatic numbering per year (`QD-2026-0001`, prefix configurable),
  payment terms, validity date, notes, business profile with dealer
  number, phone and optional logo.
- Professional printable Hebrew RTL quote (HTML print view, save as
  PDF from the browser) plus a stdlib-generated summary PDF.
- Status tracking: draft -> sent -> approved/rejected, reopen rejected.
- Reminder list: sent quotes with no decision within N days.
- Dashboard and monthly report; CSV export/import for catalog and
  quotes; fictional demo seed.
- Two interfaces: a CLI and a token-protected local Hebrew RTL web UI.
- Python 3.11+ standard library only. Fully local, no network calls,
  no accounts, data in one SQLite file.

## Quick start

```bash
PYTHONPATH=src python3 -m quotedesk --db quotedesk.db init
PYTHONPATH=src python3 -m quotedesk --db quotedesk.db seed-demo
PYTHONPATH=src python3 -m quotedesk --db quotedesk.db dashboard
PYTHONPATH=src python3 -m quotedesk --db quotedesk.db due-reminders --days 7
```

Create a quote:

```bash
PYTHONPATH=src python3 -m quotedesk --db quotedesk.db catalog add "Site visit" 350 --unit visit
PYTHONPATH=src python3 -m quotedesk --db quotedesk.db quote create \
  --client "Dana Levi" --client-phone 050-1234567 \
  --catalog-item 1:1 --item "Extra cable|3.5|90|meter" \
  --discount-percent 5 --sent
PYTHONPATH=src python3 -m quotedesk --db quotedesk.db quote print QD-2026-0001 --out quote.html
```

Web UI (token of at least 16 characters, via environment only):

```bash
QUOTEDESK_TOKEN=choose-a-long-random-token \
  PYTHONPATH=src python3 -m quotedesk --db quotedesk.db serve --port 8000
# open http://127.0.0.1:8000/
```

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Documentation

See `docs/` - PRD, SPEC, ARCHITECTURE, SECURITY, USER_GUIDE, MEETING
and REPORT. Suggested list price: $29.
