# StockDesk Pro — PRD

## The Problem
A small/retail business manages inventory in Excel or in its head: a product runs out without anyone noticing,
orders to suppliers are forgotten, no one knows how much money is "sitting" on the shelf, and dead products
take up space and budget.

## The User
The owner of a single small business (a shop, a small warehouse, a service business with parts). One computer,
no IT team, no desire to pay a monthly subscription or upload data to the cloud.

## What the Product Does
- A product catalog with SKU, cost/price (agorot), reorder point, and reorder quantity.
- Suppliers with lead time and contact details.
- Inventory derived from movements only (purchase/sale/adjustment/return/damage/count) — a full history,
  a number cannot be "overwritten" without a trace, and it cannot go below zero.
- Purchase orders with a life cycle: draft → sent → partially received → received/cancelled.
  Goods receipt creates stock movements automatically, in a single transaction.
- Low-stock alerts + a reorder plan grouped by supplier with a cost estimate.
- Inventory valuation (cost and retail) by category, and dead-stock identification (no sale for X days).
- CSV import/export, Markdown reports in Hebrew, a printable purchase order document.
- A local web interface in Hebrew RTL + a full CLI. Everything in a single SQLite file.

## What the Product Does Not Do (Intentionally)
- It does not send messages/emails to suppliers — only a purchase order document for printing/manual sending.
- It does not connect to any external service; there are no accounts, no cloud, no telemetry.
- It does not manage invoices/VAT/accounting — it is not a substitute for an accountant.
- It is not multi-user and not multi-branch in this version.

## Success Metrics
- The business owner knows at any moment what is about to run out, and what to order from whom and for how much.
- Zero "ran out in the middle of the day" surprises for products with a defined reorder point.
- The inventory value is known as a single number, without counting manually.

## Out of Scope for the Next Version (Candidates)
Barcode/scanning, a lead-time alert based on the expected date, multiple supplier prices per product,
PDF export, scheduled backup.
