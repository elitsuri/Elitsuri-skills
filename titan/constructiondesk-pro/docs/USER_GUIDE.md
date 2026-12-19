# ConstructionDesk Pro - User Guide

This guide walks through one complete job, from an empty database to invoices,
payments and reports. Every command below runs in order against a fresh
database file named `demo.db`, and IDs start at 1. All names and amounts are
fictional examples. Money is typed as a decimal, for example `1250.50`.

If you installed from the zip, first see "Windows" at the end of this guide.
Otherwise install with:

```bash
python -m pip install .
```

## 1. Create the database and the client

```bash
constructiondesk --db demo.db init
constructiondesk --db demo.db client add --name "Harborview Homes LLC" --email projects@harborview.example --phone 555-0101 --contact "Example Contact" --address "12 Example Avenue"
constructiondesk --db demo.db client list
```

The client gets ID 1. The database path can also be set once with the
`CONSTRUCTIONDESK_DB` environment variable instead of repeating `--db`.

## 2. Create the project and start it

The contract value is 120000.00. A new project starts as `planned`; move it to
`active` when work begins.

```bash
constructiondesk --db demo.db project add --client 1 --name "Riverside Duplex Build" --site-address "7 Demo Lane" --contract 120000.00 --start-date 2026-03-02 --end-date 2026-09-30 --manager "Example Manager"
constructiondesk --db demo.db project status 1 active
constructiondesk --db demo.db project show 1
constructiondesk --db demo.db project list
```

## 3. Set the budget

Three budget lines (IDs 1, 2 and 3) totalling 84000.00:

```bash
constructiondesk --db demo.db budget add --project 1 --category Foundations --planned 28000.00 --notes "Excavation and concrete"
constructiondesk --db demo.db budget add --project 1 --category Framing --planned 34000.00 --notes "Timber and structural work"
constructiondesk --db demo.db budget add --project 1 --category Finishes --planned 22000.00 --notes "Interior finishes"
constructiondesk --db demo.db budget list --project 1
```

## 4. Plan tasks with a dependency chain

Task 2 depends on task 1, and task 3 depends on task 2. A task cannot move
above 0% until its dependency is 100% complete, so finish them in order:

```bash
constructiondesk --db demo.db task add --project 1 --title "Site preparation" --due-date 2026-03-13
constructiondesk --db demo.db task add --project 1 --title "Foundation pour" --due-date 2026-04-03 --depends-on 1 --milestone
constructiondesk --db demo.db task add --project 1 --title "Framing" --due-date 2026-05-29 --depends-on 2 --milestone
constructiondesk --db demo.db task progress 1 --percent 100
constructiondesk --db demo.db task progress 2 --percent 60
constructiondesk --db demo.db task list --project 1
```

Task 3 is still blocked: trying `task progress 3 --percent 10` now would be
refused until the foundation pour reaches 100%.

## 5. Add a subcontractor and subcontract

```bash
constructiondesk --db demo.db subcontractor add --name "BrightSpark Electrical" --trade Electrical --phone 555-0111 --email jobs@brightspark.example
constructiondesk --db demo.db subcontract add --project 1 --subcontractor 1 --trade Electrical --agreed 18500.00 --start-date 2026-04-20 --end-date 2026-08-14
constructiondesk --db demo.db subcontract status 1 active
constructiondesk --db demo.db subcontract list --project 1
```

## 6. Track materials

Plan 2000 concrete blocks and 300 framing boards, record deliveries, then
record what the crew has used. You cannot use more than is on hand.

```bash
constructiondesk --db demo.db material add --project 1 --name "Concrete blocks" --unit pcs --planned-qty 2000 --unit-cost 2.40 --supplier "Demo Builders Merchant"
constructiondesk --db demo.db material add --project 1 --name "Framing lumber" --unit boards --planned-qty 300 --unit-cost 18.75 --supplier "Sample Timber Yard"
constructiondesk --db demo.db material receive 1 --quantity 1200
constructiondesk --db demo.db material use 1 --quantity 900
constructiondesk --db demo.db material receive 2 --quantity 300
constructiondesk --db demo.db material use 2 --quantity 180
constructiondesk --db demo.db material list --project 1
constructiondesk --db demo.db report shortages
```

The shortage report shows concrete blocks still to receive: 2000 planned minus
1200 received leaves 800 to arrive, with 300 on hand. Lumber is fully
delivered, so it does not appear as a shortage.

## 7. Record expenses, and void a mistake

Expenses link to budget lines so budget-vs-actual stays meaningful. The third
expense is a duplicate entered in error: void it with a reason instead of
deleting it. Voided expenses stay visible but leave the actuals.

```bash
constructiondesk --db demo.db expense add --project 1 --budget-line 1 --category Foundations --notes "Ready-mix concrete delivery" --vendor "Demo Concrete Co" --amount 9250.50 --date 2026-03-20
constructiondesk --db demo.db expense add --project 1 --budget-line 2 --category Framing --notes "Lumber package" --vendor "Sample Timber Yard" --amount 12750.00 --date 2026-04-10
constructiondesk --db demo.db expense add --project 1 --budget-line 2 --category Framing --notes "Duplicate delivery note entered in error" --vendor "Sample Timber Yard" --amount 500.00 --date 2026-04-10
constructiondesk --db demo.db expense void 3 --reason "Duplicate of the lumber package invoice"
constructiondesk --db demo.db expense list --project 1
constructiondesk --db demo.db report budget --project 1
```

Actual spend is 9250.50 + 12750.00 = 22000.50 against the 84000.00 budget.

## 8. Approve a change order

The client asks for upgraded insulation at 8500.00. A change order only
changes the contract when it is approved, and it must be submitted first:

```bash
constructiondesk --db demo.db change-order add --project 1 --title "Upgraded insulation package" --description "Higher-spec wall and roof insulation requested by the client" --amount 8500.00
constructiondesk --db demo.db change-order status 1 submitted
constructiondesk --db demo.db change-order status 1 approved
constructiondesk --db demo.db change-order list --project 1
constructiondesk --db demo.db project show 1
```

The revised contract is now 120000.00 + 8500.00 = 128500.00. Draft, submitted
and rejected change orders never change the contract value.

## 9. Invoice progress, within the contract cap

Total invoiced can never exceed the revised contract of 128500.00. Invoice
two progress claims totalling 55000.00; numbers INV-0001 and INV-0002 are
assigned automatically:

```bash
constructiondesk --db demo.db invoice add --project 1 --description "Progress invoice: foundations stage" --amount 30000.00 --issue-date 2026-04-01 --due-date 2026-04-15
constructiondesk --db demo.db invoice add --project 1 --description "Progress invoice: framing stage deposit" --amount 25000.00 --issue-date 2026-05-01 --due-date 2026-05-15
constructiondesk --db demo.db invoice list --project 1
```

## 10. Record payments (no overpayment)

Pay the first invoice in full and part of the second. A payment larger than an
invoice's outstanding balance is refused.

```bash
constructiondesk --db demo.db payment add --invoice 1 --amount 30000.00 --date 2026-04-12 --method "bank transfer"
constructiondesk --db demo.db payment add --invoice 2 --amount 10000.00 --date 2026-05-01 --method "bank transfer"
constructiondesk --db demo.db payment list --invoice 2
constructiondesk --db demo.db balance --project 1
```

The balance shows: revised contract 128500.00, invoiced 55000.00, paid
40000.00, outstanding 15000.00, and 73500.00 still available to invoice.

## 11. Safety checks and daily logs

A failed safety check stays open until the corrective action is done and the
check is resolved with the date it was fixed:

```bash
constructiondesk --db demo.db safety add --project 1 --date 2026-04-02 --inspector "Example Inspector" --item "Scaffold guardrail, north elevation" --result fail --corrective-due 2026-04-06 --notes "Top guardrail absent above the loading bay"
constructiondesk --db demo.db safety resolve 1 --date 2026-04-05
constructiondesk --db demo.db safety list --project 1
constructiondesk --db demo.db log add --project 1 --date 2026-03-20 --weather "Dry, light wind" --crew-count 6 --work-done "Foundation concrete poured for unit A"
constructiondesk --db demo.db log add --project 1 --date 2026-03-23 --weather "Rain until midday" --crew-count 4 --work-done "Formwork stripped, blockwork started" --delays "Rain delayed start by two hours"
constructiondesk --db demo.db log list --project 1
```

## 12. Reports

```bash
constructiondesk --db demo.db report dashboard
constructiondesk --db demo.db report budget --project 1
constructiondesk --db demo.db report arrears
constructiondesk --db demo.db report schedule --project 1
constructiondesk --db demo.db report shortages
constructiondesk --db demo.db report cashflow
```

Arrears lists only amounts past their due date, so the 15000.00 outstanding on
INV-0002 appears there once 2026-05-15 has passed and it is still unpaid. Add
`--json` before the subcommand for script-friendly output, for example
`constructiondesk --db demo.db --json report dashboard`.

## 13. Web dashboard

```bash
CONSTRUCTIONDESK_TOKEN=choose-a-long-random-token-42 \
  constructiondesk --db demo.db serve --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/` and sign in with the token. Prefer the
environment variable over `--token`, which is visible in the process list
and shell history. The dashboard shows
totals, projects, arrears and shortages, and its forms cover everyday entry
(clients, projects, tasks, expenses, change orders, invoices, payments,
safety checks, daily logs) under the same rules as the CLI. Keep the bind
address on 127.0.0.1 unless you deliberately want LAN
access, in which case a strong token is required (at least 24 characters
with at least 8 distinct characters). For access beyond a trusted LAN use
a TLS-terminating reverse proxy and set `CONSTRUCTIONDESK_COOKIE_SECURE=1`.

## 14. Export, import and backups

```bash
constructiondesk --db demo.db export backup-folder
constructiondesk --db restored.db init
constructiondesk --db restored.db import backup-folder
```

Export writes one CSV per table with money as exact integer cents and
spreadsheet-formula escaping. Import refuses to overwrite a non-empty database
unless you pass `--replace`. For a simple backup, copying the `demo.db` file
while the program is not running also works; keep copies off the machine.

## 15. Explore the demo seed instead

To look around with fictional data before entering your own, use a separate
empty file so the walkthrough above stays untouched:

```bash
constructiondesk --db explore.db init
constructiondesk --db explore.db demo
constructiondesk --db explore.db report dashboard
```

## Windows

The sale zip ships three batch files:

1. Install Python 3.11 or newer from python.org, ticking "Add python.exe to
   PATH" in the installer.
2. Unzip ConstructionDesk Pro and double-click `install.bat`. It creates a
   local virtual environment and installs the program into it; no admin
   rights are needed.
3. Double-click `run.bat` to start the dashboard on this computer, or open a
   terminal in the folder, activate the virtual environment, and use the
   `constructiondesk` commands from this guide.
4. Optional: double-click `build-exe.bat` to build a standalone
   `ConstructionDeskPro.exe` with PyInstaller on your Windows machine.

Honest note: the zip contains no prebuilt EXE. Releases are built on a Linux
machine without Wine, so a real Windows executable cannot be produced or
tested there. `build-exe.bat` builds it locally on Windows instead of shipping
an unverified binary. The Python version above is the fully supported route.

## Troubleshooting

- "Invoice would exceed the revised contract" - approve the change order
  first, or invoice a smaller stage; the message states how much room is left.
- "Payment exceeds the outstanding balance" - check `invoice list` for what
  is actually owed on that invoice.
- "Dependency is not complete" - set the earlier task to 100% before starting
  the dependent task.
- "Not enough on hand" - receive the delivery before recording usage.
- Dashboard will not start on a network address - set a strong token via
  `CONSTRUCTIONDESK_TOKEN` (preferred) or `--token`; non-loopback binds
  require at least 24 characters with at least 8 distinct characters.
