---
name: access-review-check
description: Run or audit a periodic access review. Match accounts to people and owners, find access that outlived its reason, and record decisions that can be shown to an auditor.
---

# Access Review Check

Use at the periodic access review, after a departure, and before an audit asks who can reach what. This checks one review. It does not disable accounts on its own.

1. Fix the scope: which systems, which account types (human, service, integration, break-glass), and which period. A review that covers the admin console and not the database answers half the question.
2. Get the account list from each system rather than from a spreadsheet: every account with owner, role, last activity, creation date and how it authenticates. A hand-maintained list is out of date before the meeting.
3. Match accounts to people: joiners, leavers, contractors whose engagement ended, and shared accounts with no individual owner. A leaver's account that still authenticates is the first finding in every review.
4. Check privilege breadth: admin and write access, roles that grant more than the job needs, and permission groups nobody can explain. Ask for the reason behind the access, not for a yes.
5. Check service accounts and keys: owner, purpose, last rotation, last use, and whether the credential still works. An orphaned key with no owner is a finding even when it is unused.
6. Check the evidence of the review itself: who approved each decision, when, what changed as a result, and where the record lives. A review with no removals is either perfect or not happening.
7. Check the follow-through: access removed inside the stated window, tickets closed, and the next review scheduled. A decision recorded and never executed is worse than no review, because it looks done.
8. Return `system | account | owner | role | last activity | decision | executed | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not disable an account without the owner's approval.

## Worked checks

- Three accounts belong to people who left last quarter and all three still authenticate. The joiner-leaver list is the source of truth, not the review spreadsheet.
- A shared `deploy` account has write access to production and no individual owner. Four people use it, so nobody can be held to a decision about it.
- An API key last used 14 months ago still carries admin scope and has no owner. Unused is not harmless: it works, and nobody would notice it being used.
- The review records "approved" for every account and no access changes. That is the finding: a review that removes nothing has not reviewed anything.
