# Client delivery protocol

The full path from "yes" to a system the client runs without us.
Each stage has an exit condition; do not skip ahead because the client
is in a hurry — hurry is exactly when gates matter.

## 1. Kickoff — freeze the deal
Exit: one-page scope approved (deliverables, out-of-scope, price,
payment milestones, timeline, approver). Deposit terms clear.
Change rule agreed: in scope / capped goodwill (logged) / paid change.

## 2. Access — least privilege, no passwords
Exit: dedicated user or scoped API key granted through the provider's
own flow; method and revocation recorded; zero secrets in chat, email
or the project file. Sample/test data only until UAT.

## 3. Build — visible milestones
Exit: each milestone demoed (sample data labeled as example), owner and
date kept current in the project file, blockers named the day they appear.

## 4. Internal QA — break it before the client does
Exit: happy path, empty input, duplicate run, wrong input and external
service down all tested. Anything that can double-send, double-charge
or delete has an idempotency guard and a dry-run mode. Backup/export of
the previous state exists and the rollback sentence is written.

## 5. Client UAT — a signature, not a vibe
Exit: Hebrew acceptance checklist tested by the client, pass/fail per
deliverable, fixes logged against scope, sign-off recorded.

## 6. Go-live — gates or no launch
Exit: `delivery_tracker.py gate` returns READY (scope, deposit, secure
access, backup, rollback, UAT, final-payment terms, QA done, nothing
blocked). Launch in a quiet window, watch first real runs, confirm the
first real outcome to the client the same day, clean test records.

## 7. Handover — the client owns it
Exit: one-page how-it-works, training done, pause/stop instructions,
error guide, every access transferred or revoked deliberately, final
invoice per milestones, measured-results summary, testimonial requested
(verbatim, written permission only), one next-step offer, file archived.

## 8. Support window — defined, then sold
Exit: window length, bug-vs-change line, response time and the paid
care plan after the window are all in writing before the window starts.
