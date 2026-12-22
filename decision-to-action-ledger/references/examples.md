# Decision ledger review cases

All names and cases are fictional.

## The target date is still open

- `10:00, project owner`: "Keep the old form live through the pilot."
- `10:06, designer`: "Maybe release the new one Friday if testing passes."
- `10:09, project owner`: "Lina, please write the test checklist."
- `10:10, Lina`: "I can draft it."

Expected:

| ID | Kind | Item | Owner | Status | Due or effective | Source |
| --- | --- | --- | --- | --- | --- | --- |
| D1 | Decision | Keep the old form live through the pilot | Project owner | Decided | Through pilot | 10:00 |
| A1 | Action | Draft the test checklist | Lina | Accepted for drafting only | Not stated | 10:09, 10:10 |
| P1 | Proposal | Release Friday if testing passes | Not assigned | Proposed | Friday, calendar date not established | 10:06 |

Next question: Who decides whether the tests passed and confirms the release date?

## Explicit supersession

The authorized owner first says to test with 10 volunteers, then explicitly says to replace that with 5 volunteers. Keep 5 in the current decisions; mark the 10-person decision superseded with its own anchor. Do not combine them and do not change an independent due date.

## Conflicting notes

One summary says delivery is at 14:00; a separate note says 16:00 without identifying a final decision or timezone. Record an open conflict and both sources. Do not choose the later-written note simply because it is newer. An unrelated lunch location does not belong in the ledger.
