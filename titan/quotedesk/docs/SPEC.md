# QuoteDesk - Functional Specification

## Business profile

Business name, dealer number (5-15 digits), phone, email, address,
optional logo path (raster image embedded in the print view),
quote-number prefix, default payment terms, default validity days
(30), default VAT rate (18%).

## Price catalog

Items have name, description, category, unit and ex-VAT unit price;
they can be searched, updated, deactivated and deleted. Quote lines
snapshot the catalog name/price at creation time, so later catalog
edits never change an issued quote.

## Quotes

- Client name (required), phone, email, address.
- 1-200 lines: catalog item + quantity, or free text
  (description, quantity, unit price, unit). Quantities may be
  fractional (up to 3 decimal places).
- Discount: percent of subtotal XOR fixed amount; never above the
  subtotal. Applied before VAT.
- VAT: rate per quote (default 18%). Prices are ex-VAT by default;
  with VAT-included pricing the net/VAT split is derived from the
  gross. All steps use `Decimal` quantized to agorot, ROUND_HALF_UP:
  line totals, discount, VAT. Net + VAT always equals the total.
- Issue date, validity (days or explicit date, not before issue),
  payment terms (profile default), notes.
- Numbering: `PREFIX-YEAR-NNNN`, sequence per year, allocated
  atomically inside the insert transaction.
- Statuses: draft -> sent -> approved/rejected; sent -> draft;
  rejected -> draft; approved is terminal. Sent/decided dates are
  recorded. New quotes start as draft or sent.
- Duplicate creates a fresh draft with a new number and same lines.

## Reminders, dashboard, report

- Reminders: sent quotes whose sent date (fallback issue date) is at
  least N days ago (default 7), oldest first, flagging expired ones.
- Dashboard: counts and totals by status, approved/pending sums,
  approval conversion percent, average quote, reminders due,
  expiring within 7 days, expired-but-open, catalog size.
- Report: per-month quote count, approved count/sum, quoted sum.

## Output

- Printable Hebrew RTL HTML quote labeled as a price quote and
  explicitly not a tax invoice, with business/client blocks, item
  table, totals, terms, notes and a client signature line. Browsers
  can save it as PDF.
- Summary PDF generated with the standard library only (ASCII; the
  built-in PDF font has no Hebrew glyphs - the HTML view is the full
  Hebrew document).
- CSV export (catalog, quotes; UTF-8 BOM for Excel) and import
  (catalog rows; quote lines grouped by a `ref` column), with
  per-row error reporting.

## Interfaces

CLI: `init`, `seed-demo`, `profile show/set`, `catalog
add/list/update/delete`, `quote create/list/show/status/duplicate/
delete/print/pdf`, `due-reminders`, `dashboard`, `report`,
`export`, `import`, `serve`. Web UI: dashboard, quotes list/search,
new quote, quote detail + status actions, print view, catalog,
reminders, profile - Hebrew RTL, token-protected (see SECURITY.md).
