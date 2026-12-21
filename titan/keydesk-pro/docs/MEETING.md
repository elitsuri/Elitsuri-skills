# KeyDesk Pro — design meeting

Product: KeyDesk Pro 1.0.0 (TITAN Desk Pro line)
Scope: local-first management for a locksmith / key-cutting shop.
Attendees (roles): product lead, domain reviewer (locksmithing),
backend engineer, QA reviewer.

## Why this product

Locksmiths run three businesses at once: a counter (key cutting,
retail), a van (callouts, installations) and a key-control office
(master systems, restricted blanks, codes). Generic POS software
handles the first and ignores the other two — which are exactly
where the legal and security risk sits. KeyDesk Pro is built around
that risk: ID verification before entry, authorization for
code-cut keys and destructive safe opening, restricted blanks that
cannot leak over the counter, and a key registry that can answer
"who holds a master key right now?"

## Decisions

1. **Eight job kinds, one jobs table, per-kind pipelines.**
   Key cutting, callout, installation, rekey, master-key, safe,
   automotive and lock repair share money, lines, deposits and QC,
   but their stage graphs differ (callouts dispatch; site work is
   scheduled; bench work is assessed). One table with a
   kind-specific transition map keeps reporting simple without
   forcing a fake uniform pipeline.
2. **ID verification is a hard gate, not a note.** A callout cannot
   move from on-site to in-progress until ID type (and last 4) is
   recorded. Backup validation also rejects a backup in which a
   callout progressed without verification — the record must be
   defensible after the fact.
3. **Authorization notes for keys made without a sample.**
   Code-cut and decoded keys, and destructive safe opening, require
   a recorded authorization note at booking. Duplication from a
   sample does not.
4. **Restricted blanks are controlled stock.** A restricted blank
   can only be consumed against a master-key-system job or with an
   authorization note, and can never be sold retail. Key
   codes/bittings are stored masked; reveal is limited to master
   locksmith / manager roles and every reveal is access-logged.
5. **Master-key hierarchy is explicit.** Systems declare 1–4
   levels (grand master, master, sub-master, change); keys can only
   be issued at levels the system has; the same key code cannot be
   outstanding to two holders; shrinking a hierarchy under issued
   keys is blocked; a system cannot be retired with keys out.
6. **Automotive work requires a VIN.** Shape-validated (17 chars,
   no I/O/Q) with vehicle and immobilizer notes, because
   transponder programming without a vehicle record is how shops
   lose disputes.
7. **Money rules inherited from the Desk line.** Integer cents,
   basis points, currencies grouped never converted, payments
   capped at balance and serialized under BEGIN IMMEDIATE,
   idempotency keys scoped to the full operation, refunds by
   original route, gift-card ledger exactly-once, sequential VAT
   invoices with retired numbers, aggregate claim caps, unclaimed
   storage/disposal policy, payroll with rate snapshots.
8. **Surcharges stack transparently.** Rush (express/same-day/
   emergency), after-hours percentage and callout travel fee are
   separate line items in the job total and on the invoice, so the
   customer sees exactly what the 2 a.m. lockout cost and why.
   Over-large discounts are rejected, never silently capped.
9. **Staff licensing is first-class.** Licence and insurance
   expiry dates with missing/expiring/expired warnings on the
   dashboard and in reports — an unlicensed locksmith on a callout
   is a business-ending risk in many jurisdictions.
10. **Local-first, stdlib only.** One SQLite file, Python standard
    library, localhost read-only dashboard with strict Host
    validation and HTML escaping, CSV with formula-injection
    escaping, semantically validated JSON backup/restore that
    merges high-water counters so ticket/invoice/key-tag numbers
    are never reissued.

## Non-goals for 1.0.0

- No cloud sync, multi-branch, or customer-facing booking.
- No key-code databases or bitting lookup (codes are recorded by
  the shop, not supplied).
- No dispatch routing/maps; callouts record address and assignee.
- No card processing; payments are recorded, not taken.

## Risks noted

- Code records are sensitive: masked by default, role-gated reveal,
  access log. The database file itself should be protected by the
  shop (OS account / disk encryption) — documented, not solved.
- Payroll piece rate is per finished assignment on the job
  subtotal; shops that split piece work differently should use one
  assignment per paid stage.
