# Protocol — from agreed price to collected money

1. **Agree in writing first.** Deposit / milestone / final balance for
   business projects; prepaid bundle and renewal point for tutoring.
   Amounts, due dates and what each stage delivers are written before
   work starts. Nothing unwritten is ever charged later.
2. **Create the record** when the payment request is issued: alias,
   track, description, amount, currency, issued and due dates.
3. **Remind on the ladder.** Run `payment_tracker.py reminders` daily;
   a human approves recipient, balance, wording and channel, then
   sends and logs the reminder (date + level) so anti-spam gaps hold.
4. **Record partials as events.** Balance updates; reminders speak only
   about the remaining balance.
5. **Freeze on dispute/cancellation.** Stop reminders the same day,
   log the claim, human decides. No discount, write-off, installment
   plan or refund without explicit approval.
6. **Acknowledge receipt** the day money lands; record the event and,
   when fully paid, the paid date.
7. **Report monthly** with `metrics --month YYYY-MM --target <n>`:
   collected vs target, on-time %, days to pay, reminders per paid
   invoice, disputed/cancelled counted separately. Compare only with
   the same definitions in earlier months.
