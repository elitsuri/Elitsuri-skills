# QuoteDesk - Product Requirements

## Problem

Israeli tradespeople and freelancers lose jobs because quotes are sent
late, look unprofessional, contain VAT arithmetic mistakes, or are
never followed up. Spreadsheet and chat-message quotes have no
numbering, no status and no reminder that a client has been silent
for two weeks.

## Target users

Electricians, renovators, AC installers, photographers, designers and
similar solo/small businesses in Israel who quote in shekels with 18%
VAT and need a document in Hebrew, right-to-left.

## Goals

1. Produce a professional, clearly labeled price quote in under a
   minute from a reusable price catalog.
2. Exact money math: subtotal, discount, net, 18% VAT, total - no
   floating-point drift, ever.
3. Never lose a quote: automatic numbering, status tracking and a
   reminder list for unanswered quotes.
4. Fully local and private: no account, no cloud, no network calls;
   client data stays in one SQLite file the owner controls.
5. Work both from the terminal (scriptable) and a Hebrew web UI.

## Non-goals

- Not accounting software: a quote is not a tax invoice, receipt or
  bookkeeping record, and the product says so everywhere.
- No payments, e-signatures, email/WhatsApp sending, multi-user
  accounts, or cloud sync in v1.
- No CRM beyond the client fields on each quote.

## Success criteria

- A demo user can seed fictional data, create a quote from the
  catalog, print it, mark it sent/approved and see it in reminders
  and the dashboard without reading code.
- Test suite covers money/VAT/discount math, numbering, status flow,
  reminders, storage, CLI, CSV and web auth, and passes fully.
