# RealtyDesk — Product Requirements Document

## Problem
Independent real-estate agents in Israel track buyers, renters, and listings
in notebooks, phone contacts, and chat threads. When a new property arrives,
remembering which clients it fits — and who was promised a call back today —
depends on memory. Missed follow-ups and forgotten matches lose deals.

## Target user
A solo agent or small office (1-5 agents) working sale and rental listings,
comfortable with WhatsApp, wanting a tool that runs on their own computer
with no subscription and no client data leaving the machine.

## Goals
1. Add a property, immediately see matching clients (and the reverse).
2. Never lose a follow-up: one "call back today" list, overdue first.
3. Turn a match into a ready-to-send Hebrew WhatsApp message in one step,
   without auto-sending anything.
4. See the whole pipeline at a glance: statuses, listings, match coverage.
5. Own the data: one local file, CSV in/out, no account, no cloud.

## Non-goals
- No automatic messaging, scraping of listing portals, or CRM marketing
  automation. Message text is generated for manual review and sending.
- No multi-user cloud sync, payments, contracts, or e-signatures.
- No valuation/pricing models; prices are whatever the agent enters.

## Core user stories
- As an agent, when an owner lists a flat with me, I enter it and instantly
  get the clients to call, ranked, with reasons I can say out loud.
- As an agent, when a new buyer calls, I enter their budget/areas/rooms and
  instantly see which of my listings to offer.
- As an agent starting my day, I open one list: who is overdue, who is due
  today, negotiating clients first.
- As an agent, I copy a prepared WhatsApp message per match and send it
  myself.
- As an office owner, I export everything to CSV for backup or migration.

## Success criteria
- Matching both ways with explainable scores; hard rules never violated
  (closed clients, sold/rented/archived listings, kind mismatch, missing
  required feature, far over budget, rooms out of range).
- Follow-up list correct for overdue/today/upcoming/closed.
- Full workflow usable from CLI and from the Hebrew RTL web UI.
- 100+ automated tests, all passing, standard library only.

## Pricing hypothesis
One-time $39 license positioning for a solo agent (see REPORT.md).
