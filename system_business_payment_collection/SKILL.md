# System Business Payment Collection

Use this skill **after a sale**: tracking payment requests for business
projects (deposit, milestone, final balance) and tutoring packages
(prepaid bundle, renewal), preparing reminders, confirming receipt, and
reporting money actually collected. It complements the audit skill
(which prices), client delivery (which ships) and lead follow-up (which
answers before the sale). None of those collect the money; this one does.

## Track facts, invent nothing

- One record per payment request: alias only (`CLIENT_A`, `STUDENT_B`),
  track, description, amount, currency, paid amount, issued date, due
  date, paid date, payment events, reminders sent, dispute/cancel flag.
- Never invent VAT, late interest, fees, cancellation terms or legal
  consequences. Only what the written agreement, an official document
  or the accountant says may appear in a message. If it is not written,
  it is not charged and not threatened.
- Currencies are never mixed or converted without a stated rate.
- No card numbers, bank details, passwords, ID numbers or private
  addresses in records, logs or templates. Payment links come only from
  an approved payment provider and are pasted in at send time.

## Reminder ladder (prepare, never auto-send)

`scripts/payment_tracker.py reminders <file>` prepares due texts:
level 1 friendly heads-up 1–3 days before, level 2 on the due date,
level 3 gentle nudge 1–7 days late, level 4 warm "let's close this
together" at 8+ days. Every text states the exact remaining balance
(partial payments remind on the balance only), the service, the due
date and one payment link, and offers help instead of blame.

Anti-spam is built in: never two reminders the same day, at least three
days between reminders unless the level escalated. A human approves the
recipient, amount, wording and channel before anything is sent. No
mass sends, no pressure, no repeated messages without agreement.

## Freeze on dispute or cancellation

The moment a client disputes an amount or a deal is cancelled, mark
`status_override` and reminders stop immediately. Document the claim
with `templates/dispute-log.he.md`; a human decides. Discounts, debt
write-offs, installment plans and refunds need explicit human approval
— the skill proposes, it never grants.

## Confirm and measure honestly

- On payment, send a short receipt acknowledgement
  (`templates/receipt-ack.he.md`) and record the payment event.
- Metrics come only from real records (`metrics` command): average days
  from issue to paid, % paid on time, reminders per paid invoice.
  Disputed/cancelled records are excluded and counted separately.
  Empty data returns "unknown", never a fake zero.
- Monthly progress counts money **collected** in the month against the
  target — not open invoices, not promises. Report % of target and the
  remaining gap, without client names or identifying details.

## Boundaries

Anonymous System Business only; no personal name, employer or link to
personal accounts. Students pay for tutoring/guidance packages only.
This skill does not charge cards, issue official invoices, give legal
advice or do legal collection.
