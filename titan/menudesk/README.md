# MenuDesk

Dish costing for restaurants and cafes — know exactly what every plate
costs, what it should sell for, and which dishes are quietly losing
money. MenuDesk runs entirely on your own computer: no account, no
cloud, no network. Python 3.11+ standard library only.

## What it does

- **Ingredients** priced per kg, per litre, or per piece, each with a
  waste percentage (trimming, peeling, spoilage). MenuDesk works out
  the effective cost of one *usable* unit.
- **Dishes as recipes**: quantities of ingredients per plate.
- **Exact costing** with `Decimal` arithmetic — no float rounding in
  your money. Dish cost, food-cost % of the sale price, gross profit
  and margin.
- **Recommended price** for a target food-cost % (30% by default),
  shown before VAT and including 18% VAT.
- **Instant repricing**: change one ingredient price and every dish
  using it is recalculated immediately, with a before/after report.
- **Alerts**: dishes over their food-cost target are flagged red in
  the web UI and listed by the `alerts` command.
- **Menu report** sorted from most to least profitable, plus a
  dashboard with averages, totals and extremes.
- **CSV export/import** for spreadsheets and backups.
- **Two interfaces**: a full CLI and a local Hebrew RTL web UI
  protected by an access token.

## Quick start

```bash
python -m menudesk --db menudesk.db init
python -m menudesk --db menudesk.db seed-demo     # fictional demo menu
python -m menudesk --db menudesk.db dashboard
python -m menudesk --db menudesk.db report
python -m menudesk --db menudesk.db alerts
```

Build your own menu:

```bash
python -m menudesk ingredient add "Ground beef" --unit kg --price 62 --waste 8
python -m menudesk dish add "Classic burger" --category Mains --price 48
python -m menudesk dish add-line "Classic burger" "Ground beef" 0.180
python -m menudesk dish show "Classic burger"
python -m menudesk ingredient price "Ground beef" 68   # reprices all dishes
```

Sale prices are entered **before VAT**; use `--price-incl-vat` if you
only know the menu price including 18% VAT.

## Web UI

```bash
python -m menudesk token                 # prints a random token
MENUDESK_TOKEN=<that token> python -m menudesk --db menudesk.db serve
# open http://127.0.0.1:8000 and log in with the token
```

## How the math works

- Effective unit cost = `price / (1 - waste% / 100)`. Potatoes at
  4.80/kg with 20% waste really cost 6.00 per usable kg.
- Dish cost = sum of `quantity x effective unit cost`.
- Food-cost % = `dish cost / sale price (ex-VAT) x 100`.
- Recommended price (ex-VAT) = `dish cost / (target% / 100)`;
  including VAT multiply by 1.18.
- A dish is flagged when food-cost % is strictly above its target
  (global target, or a per-dish override). Exactly on target is fine.

## Data and privacy

Everything lives in one local SQLite file. Decimals are stored as
exact text. No telemetry, no network calls, no personal data. The
demo menu is fictional.

## Development

```bash
make test    # 160+ unit tests, standard library only
make demo    # throwaway demo database + dashboard
```

Documentation: [PRD](docs/PRD.md) · [SPEC](docs/SPEC.md) ·
[ARCHITECTURE](docs/ARCHITECTURE.md) · [SECURITY](docs/SECURITY.md) ·
[USER_GUIDE](docs/USER_GUIDE.md) · [MEETING](docs/MEETING.md) ·
[REPORT](docs/REPORT.md)

License: MIT. Built by TITAN Software Labs.
