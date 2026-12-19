# ProfitDesk - Product Requirements Document

## Problem

Israeli small online sellers often price by gut feeling. The sale
price looks healthy until VAT, shipping, packaging, card fees, the
platform subscription, returns and ad spend are subtracted - and by
then the product may lose money on every order. Spreadsheets help,
but the VAT treatment differs between an authorized dealer (osek
murshe) and an exempt dealer (osek patur), and ad decisions need a
hard ceiling: the maximum ad spend per sale and the minimum ROAS.

## Target user

A one-person or small Israeli online store (marketplace, Shopify-like
platform, or social selling) that wants a private, offline calculator
in Hebrew, with no subscription and no data leaving the computer.

## Goals

1. Per product, show net profit per order and margin percent with an
   explicit, hand-verifiable model.
2. Show the maximum ad spend per sale before losing money and the
   minimum ROAS, so ad budgets have a hard ceiling.
3. Support both VAT regimes (authorized / exempt dealer).
4. Make what-if pricing instant: change one number, see the profit.
5. Rank the catalogue by profitability with a traffic light.
6. Keep everything local and exact: standard library only, SQLite,
   Decimal money math, CSV backup.

## Non-goals

- No bookkeeping, invoicing, or tax filing; not tax advice.
- No live ad-platform, marketplace, or payment integrations.
- No multi-user accounts, cloud sync, or personal data collection.
- No inventory management beyond expected monthly units.

## Functional requirements

- FR1 Product fields: SKU, name, sale price incl. VAT, product cost,
  shipping, packaging, payment fee percent, returns percent, ad cost
  per sale, expected monthly units.
- FR2 Settings: business type, VAT rate (default 18%), platform
  monthly fee and monthly orders for spreading that fee.
- FR3 Analysis per product: net/expected revenue, each effective
  cost, profit per order, margin, contribution before ads, maximum
  ad spend, minimum and actual ROAS, traffic light, monthly
  projection.
- FR4 Traffic light thresholds: green margin >= 20%, yellow >= 5%,
  red below 5%.
- FR5 What-if without saving, in CLI and web UI.
- FR6 Dashboard/report sorted by margin, then profit, then SKU.
- FR7 Demo seed data that is clearly fictional and refuses to
  overwrite an existing catalogue without an explicit flag.
- FR8 CSV export/import including settings; import validates all
  rows before writing (atomic), replace or append mode.
- FR9 CLI covering init, seed, settings, CRUD, dashboard, report,
  what-if, export/import, serve.
- FR10 Token-protected local web UI with Hebrew RTL strings.

## Quality requirements

- Money math exact to the agora; floats rejected as money inputs.
- 100+ automated tests covering math, VAT modes, ROAS, traffic
  light, store, CLI, CSV round-trip and web authentication.
- No network calls anywhere in the application code.
- Documentation in English; product UI in Hebrew.
