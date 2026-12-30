---
name: user-data-request-runbook
description: Handle one person's data request, export or deletion, across every system that holds their data. Build the inventory, verify the result, record the evidence and answer within the deadline.
---

# User Data Request Runbook

Use when someone asks for a copy of their data, a correction or a deletion, and when a request has to be answered by a date. This runs one request end to end. It does not decide policy or legal exceptions.

1. Fix the request: who is asking, what they asked for (a copy, a correction, a deletion, a restriction), the date it arrived, and the deadline the applicable policy gives. Verify the requester's identity to the level the data deserves before exporting anything.
2. Build the inventory for that person: the account database, the application database, logs, the analytics warehouse, support tickets, email and messaging, backups, the payment processor, the CRM, and any vendor that received the data. A deletion that misses the warehouse is not a deletion.
3. For an export, define the format and the scope: machine-readable, one file, the records the person is entitled to and not other people's data that happens to reference them. Check free-text fields for third-party data before sending.
4. For a deletion, order the work: delete or anonymize in the system of record, propagate to derived copies, handle retention exceptions explicitly, and note what cannot be deleted and why (an invoice kept for tax, a fraud record, a backup with a fixed expiry).
5. Verify rather than assume: a query returning zero rows for that person in each system, a search in the index, and a check that the data is gone from caches and exports. Record the query and the result per system.
6. Handle backups explicitly: state the backup retention, that the data ages out with it, and whether a restore would reintroduce it. Do not promise a backup deletion the backup system cannot perform.
7. Answer the person in plain language: what was done, what was kept and why, and when the rest expires. Keep it short and leave internal identifiers out.
8. Return `system | data found | action | verified | exception | date`. Label each finding `confirmed`, `possible` or `not checked`. Keep the evidence somewhere that survives the deletion.

## Worked checks

- The account is deleted from the application database and the person's email is still in the support tool and the analytics warehouse. The inventory, not the deletion, was the failure.
- An export is generated from the orders table and includes the seller's bank details on a joint order. That is another person's data in the export, which is a breach rather than a courtesy.
- The person asks for deletion and an invoice is kept for the statutory period. The exception is stated in the answer with its retention date instead of being silently ignored.
- The deletion is recorded complete and a restore test a month later brings the record back. The answer has to say what a restore would do, not only that the live system is clean.
