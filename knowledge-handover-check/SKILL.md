---
name: knowledge-handover-check
description: Check a handover before someone leaves a role, goes on leave or changes team. Find the ownership that exists only in their head, the access only they hold, and the duties that will fail silently.
---

# Knowledge Handover Check

Use before a departure, a long leave, a team change, and when a bus factor is being discussed without a list. This checks what is being handed over. It does not move credentials.

1. List what the person actually owns: systems, repositories, dashboards, alerts, credentials, vendor accounts, recurring meetings and the undocumented things only they know. Ownership that lives only in their head is the risk being measured.
2. For each item, name a second person who can do the task unaided, and record whether that person has done it at least once. A backup who has never done it is a name, not a backup.
3. Check the access inventory: which accounts the person holds, which are personal rather than shared, and which would be lost the moment their account is disabled. A service that only works with one person's token is a handover item.
4. Check the recurring duties with their cadence and next date: the monthly report, the certificate renewal, the vendor invoice, the on-call rotation. A duty discovered after the person leaves is discovered by its failure.
5. Check the open work: branches, drafts, tickets and half-finished migrations, with enough context that someone else can continue or deliberately drop them.
6. Check the written artifacts: a short document per system with the entry points, the common failures and the first three things to check. A recording of a screen share is not searchable in six months.
7. Check the timing: the handover happens before the last day, with time for questions, and the successor has done the task while the person was still reachable.
8. Return `item | owner | backup | access type | next due | artifact | gap`. Label each finding `confirmed`, `possible` or `not checked`. Do not move credentials into a document as part of the review.

## Worked checks

- The deployment pipeline authenticates with a token in one person's password manager. Nothing else can deploy, and the handover does not mention it until the pipeline fails.
- A monthly compliance report comes from three exports and a spreadsheet macro that lives in one person's home directory. The report is due in three weeks.
- Two systems list a backup who has never run the procedure. The name satisfies the checklist and the bus factor is still one.
- The handover artifact is a two-hour screen-share recording. Nobody can search it for the step that matters, and the person is gone by the time anyone tries.
