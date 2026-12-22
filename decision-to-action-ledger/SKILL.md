---
name: decision-to-action-ledger
description: Turn meeting notes or chat excerpts into a decision and action ledger with source pointers. Use after a meeting, handoff or negotiation to distinguish confirmed decisions, assigned actions, proposals, open questions and conflicting notes. Do not contact anyone or change a calendar.
---

# Decision-to-Action Ledger

## Separate the record from the plan

1. Define the timeframe and read the notes in order. Assign stable anchors such as a timestamp, message ID or page and paragraph. A transcript is evidence of wording, not proof that the named person had authority.
2. Classify each item before writing it down:
   - **Decided:** The person or group empowered to decide explicitly settled it. Record any condition or effective date. If that authority is unclear, use **Proposed** and name the gap.
   - **Action:** A specific task has a named assignee in the source. Record `accepted` only if the assignee accepted; otherwise use `assigned, acceptance unknown`. If there is no assignee, it is `unassigned`. Record a due date only when stated and unambiguous.
   - **Proposed:** An option, tentative plan or suggestion. A reaction or silence is not a decision or personal commitment by itself.
   - **Open:** A question, unresolved dependency, or conflict. Record who can answer if the source says, otherwise leave it unassigned.
3. Preserve corrections. If an explicit later decision replaces an earlier decision on the same item, mark the earlier record `superseded by <ID>`. If two records disagree and neither clearly takes precedence, record both as an open conflict with their anchors. Do not average dates or merge commitments.
4. Keep relative dates as stated if the source time or intended timezone is missing. Write `not stated` for missing details, rather than inventing defaults.
5. Before handing off, confirm every decision, owner and deadline has an anchor. Keep the audience appropriate; remove unnecessary private detail from any version meant to be shared. This skill produces a draft, not a send, assignment or invite.

## Output

List confirmed decisions first, then actions, then unresolved or superseded items. Include these fields (use bullets instead of a table for narrow screens):

`ID | Kind | Item | Decider or owner | Status | Due or effective | Source`

Add a `Needs a decision` line naming the next question that most blocks progress. If there are none, say so instead of creating one.

See [worked examples](references/examples.md) for ambiguous notes and changed decisions.
