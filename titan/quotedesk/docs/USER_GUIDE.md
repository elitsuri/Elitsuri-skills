# QuoteDesk - User Guide

QuoteDesk creates price quotes. **A quote is not a tax invoice** -
after the client approves and pays, issue your invoice/receipt as
usual through your accountant or invoicing tool.

## First run

1. `quotedesk --db quotedesk.db init`
2. Optional demo: `quotedesk --db quotedesk.db seed-demo`, then
   `dashboard` and `due-reminders` to see it working. Use a separate
   database file for real work.
3. Set your profile:
   `quotedesk profile set --business-name "Or Electric"
   --dealer-number 512345678 --phone 050-1234567
   --payment-terms "50% on approval, 50% on completion"`
   Add `--logo-path logo.png` to show a logo on printed quotes.

## Price catalog

`quotedesk catalog add "Panel replacement" 2800 --category Electric
--unit unit` - prices are before VAT. `catalog list --search panel`,
`catalog update ID --unit-price 2900`, `catalog delete ID`.

## Creating a quote

```bash
quotedesk quote create --client "Dana Levi" --client-phone 050-1234567 \
  --catalog-item 2:1 --item "Extra cable|3.5|90|meter" \
  --discount-percent 5 --validity-days 30 --sent
```

`--item` is `description|quantity|unit_price[|unit]`. Use
`--discount-amount` instead of percent if you prefer, and
`--vat-included` if your prices already include the 18% VAT. The
quote is numbered automatically (for example QD-2026-0001).

## Sending and following up

- `quotedesk quote print QD-2026-0001 --out quote.html` - open the
  file and print or save as PDF; send that to the client.
  `quote pdf ... --out quote.pdf` writes a short summary PDF.
- `quotedesk quote status QD-2026-0001 approved` when the client
  agrees (or `rejected`; a rejected quote can return to `draft`).
- `quotedesk due-reminders --days 7` lists sent quotes nobody has
  answered for a week - call those clients.
- `quotedesk dashboard` and `quotedesk report` summarize pipeline
  and monthly totals.

## Web UI

Set `QUOTEDESK_TOKEN` (16+ characters) and run
`quotedesk serve --port 8000`, then open http://127.0.0.1:8000/ and
log in with the token. The Hebrew interface covers the dashboard,
quotes, catalog, reminders and profile.

## Import/export

`quotedesk export catalog --out catalog.csv`,
`quotedesk import catalog catalog.csv`, and the same for `quotes`
(import groups line rows by a `ref` column). Keep a backup copy of
your `.db` file.
