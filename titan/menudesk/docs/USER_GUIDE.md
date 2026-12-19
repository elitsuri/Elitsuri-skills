# MenuDesk — User Guide

## 1. First run
```bash
python -m menudesk --db menudesk.db seed-demo   # fictional demo menu
python -m menudesk --db menudesk.db dashboard
python -m menudesk --db menudesk.db report
python -m menudesk --db menudesk.db alerts
```
The demo deliberately contains one dish over the 30% target so you
can see the alert flow. Start your real menu in a fresh `--db` file.

## 2. Enter ingredients
Price is per kg, per litre, or per piece — the way you buy it.
Waste % is what never reaches the plate (peel, trim, spoilage).
```bash
python -m menudesk ingredient add "Potatoes" --unit kg --price 4.80 --waste 20
python -m menudesk ingredient list
```
Potatoes at 4.80/kg with 20% waste cost 6.00 per usable kg; MenuDesk
shows this effective cost for every ingredient.

## 3. Build dishes
Sale price is before VAT (or use `--price-incl-vat`).
```bash
python -m menudesk dish add "Classic burger" --category Mains --price 48
python -m menudesk dish add-line "Classic burger" "Ground beef" 0.180
python -m menudesk dish show "Classic burger"
```
Quantities are the usable amount on the plate, in the ingredient's
unit (0.180 kg of beef, 1 bun, 0.150 litre of milk).

## 4. Read the numbers
`dish show` prints cost, food-cost %, gross profit, margin, and the
recommended price (before and including 18% VAT) for your target.
`report` ranks the whole menu most-to-least profitable
(`--sort margin` or `--sort food-cost` also available). `alerts`
lists only dishes over target, worst first.

## 5. When a supplier raises prices
```bash
python -m menudesk ingredient price "Ground beef" 68
```
Every dish using beef is repriced instantly and the command prints
before/after cost and food-cost % per dish, flagging new alerts.

## 6. Change the target
```bash
python -m menudesk settings --set-target 28
python -m menudesk dish update "Cappuccino" --target 20   # per-dish
python -m menudesk dish update "Cappuccino" --target none # back to global
```

## 7. CSV backup and spreadsheets
```bash
python -m menudesk export ./menu-csv     # 3 data files + menu-report.csv
python -m menudesk import ./menu-csv     # upserts by name, all-or-nothing
```

## 8. Web UI (Hebrew RTL)
```bash
python -m menudesk token
MENUDESK_TOKEN=<token> python -m menudesk serve
```
Open http://127.0.0.1:8000, log in, and manage ingredients, dishes,
the report and alerts in the browser. Over-target dishes are red.
