# ProfitDesk

ProfitDesk is an online-store profit calculator for Israeli small
businesses. It answers, per product and per order: what is the real
net profit after VAT, product cost, shipping, packaging, payment
fees, the platform's monthly fee, returns and ad spend - and how much
can you spend on ads per sale before you start losing money?

The user interface (web UI) is in Hebrew, right-to-left. This
documentation and the CLI are in English. The application is fully
local: Python 3.11+ standard library only, one SQLite file, no
network calls, no accounts, no personal data.

## Features

- Products with sale price including VAT, product cost, shipping,
  packaging, payment-processing percent, returns percent, average ad
  cost per sale and expected monthly units.
- Business type: authorized dealer (osek murshe, 18% VAT extracted,
  input VAT on costs assumed reclaimable) or exempt dealer (osek
  patur, no VAT extraction). The VAT rate is configurable.
- Platform monthly fee spread evenly over the store's monthly orders.
- Per product: net profit per order, profit margin percent, maximum
  ad spend per sale before losing money, minimum ROAS, actual ROAS.
- Traffic-light status by margin: green at 20%+, yellow at 5-20%,
  red below 5%.
- What-if editing: change one number and see the new profit before
  saving (web preview button and CLI `what-if` command).
- Dashboard and report sorted by profitability, with projected
  monthly revenue and profit.
- Fictional demo seed data, CSV export/import for backup (settings
  included), persistent local SQLite storage.
- Exact money math with `Decimal`, rounded to agorot; every printed
  breakdown adds up exactly. See `docs/SPEC.md` for the model and a
  hand-verified example.

ProfitDesk is a planning estimate, not tax advice.

## Quick start

```bash
make demo            # demo database + dashboard + report
make test            # full test suite
```

Or directly:

```bash
export PYTHONPATH=src
python3 -m profitdesk --db profitdesk.db init
python3 -m profitdesk --db profitdesk.db seed-demo
python3 -m profitdesk --db profitdesk.db dashboard
python3 -m profitdesk --db profitdesk.db what-if --sku DEMO-MUG --sale-price 69
```

## Web UI (Hebrew, RTL)

```bash
export PROFITDESK_TOKEN='choose-a-long-random-token'   # 16+ characters
PYTHONPATH=src python3 -m profitdesk --db profitdesk.db serve
# open http://127.0.0.1:8000/ and log in with the token
```

The server refuses to start without a token. See `docs/SECURITY.md`.

## CLI reference

Global: `--db PATH` (or `$PROFITDESK_DB`, default `profitdesk.db`).

| Command | Purpose |
| --- | --- |
| `init` | Create the database and default settings |
| `seed-demo [--replace]` | Load fictional demo products |
| `settings show` / `settings set ...` | Business type, VAT rate, platform fee |
| `add --sku ... --name ... --sale-price ...` | Add a product |
| `update --sku ... [--sale-price ...]` | Change product fields |
| `list` / `dashboard` | Profitability table, best first |
| `show SKU` | Full breakdown for one product |
| `delete SKU` | Remove a product |
| `what-if --sku ... --ad-cost ...` | Preview a change, save nothing |
| `report` | Dashboard plus every breakdown |
| `export PATH` / `import PATH [--mode append]` | CSV backup / restore |
| `serve [--host --port]` | Hebrew RTL web UI (token from environment) |

## Documentation

- `docs/PRD.md` - product requirements
- `docs/SPEC.md` - exact calculation model and worked example
- `docs/ARCHITECTURE.md` - modules and data flow
- `docs/SECURITY.md` - local-server security model
- `docs/USER_GUIDE.md` - step-by-step usage
- `docs/MEETING.md` - team design meeting transcript
- `docs/REPORT.md` - build report: files, lines, tests, verification

## License

MIT. Copyright TITAN Software Labs.
