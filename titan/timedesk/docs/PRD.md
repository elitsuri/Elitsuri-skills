# TimeDesk — Product Requirements Document

## Problem

Freelancers and small professional offices (designers, accountants,
lawyers, programmers, consultants) bill by the hour but track time in
spreadsheets, notes apps, or memory. The result: forgotten hours,
rounding disputes, and a painful end-of-month scramble to reconstruct
what was done for each client and what it costs including VAT.

Cloud time trackers solve the tracking but add subscriptions, accounts,
and the exposure of client names and work patterns to a third party.

## Product

TimeDesk is a local-first billable-hours time clock:

- One-click timer per project with a live elapsed display.
- Clients and projects with per-project hourly rates and billing
  increments.
- Manual entries for work recorded after the fact.
- Alerts that catch a forgotten timer and a workday with no timer.
- A monthly per-client report (entries, hours, subtotal, 18% VAT,
  total) that can be printed or exported as PDF.
- A dashboard of today/week/month hours and the unbilled backlog.
- CSV export/import for accounting tools and backups.

Everything runs on the user's machine: Python standard library only,
one SQLite file, no network, no telemetry, no account.

## Target users

- Solo freelancers billing 1–15 clients by the hour.
- Small offices where one operator tracks billable work per client.
- Hebrew-speaking professionals (the web UI is Hebrew RTL; the CLI and
  documentation are English).

## Goals

1. Starting and stopping the timer takes one action and under five
   seconds, from CLI or browser.
2. The monthly report is correct to the cent under documented rounding
   rules, and its three money lines always add up exactly.
3. Forgotten timers and unstarted workdays surface as alerts instead
   of silently lost income.
4. The user can always get their data out (CSV) and back in.
5. Zero-install operation from a source checkout; optional `pip
   install` and a Windows launcher package.

## Non-goals

- Invoicing, payments, or tax filing (the report feeds those tools).
- Multi-user teams, permissions, or cloud sync.
- Automatic activity tracking or screenshots.
- Payroll / employee attendance.

## Success criteria

- 100+ automated tests covering timer state machine, rounding, VAT
  math, alerts, storage, CLI, CSV, and web authentication — all green.
- Demo seed shows a meaningful dashboard and report immediately.
- A new user can go from download to a stopped, billed entry using
  only the README.

## Pricing

Suggested list price: **$29 one-time**. No subscription; the data and
the tool stay with the buyer.
