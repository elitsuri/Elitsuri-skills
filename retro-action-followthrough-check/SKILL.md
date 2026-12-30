---
name: retro-action-followthrough-check
description: Check whether the actions from a post-incident review actually happened. Verify owners, deadlines, the evidence of completion, and whether the same action was assigned before.
---

# Retro Action Followthrough Check

Use at the review of a review, before the next incident, and when someone asks whether the last postmortem changed anything. This checks the actions, not the discussion.

1. Get the action list as it was written: what was promised, by whom, by when, and which incident it came from. An action with no owner or no date is a wish, and it should be marked as one rather than tracked.
2. Check each action for a verifiable completion: a merged change, a config value in place, an alert that exists, a runbook section that was added. "Discussed" and "in progress" are not completion, and a year-old in-progress action is a decision not to do it.
3. Check the same action across incidents: the same fix assigned after the second and third occurrence is the finding that matters most, because it means the process produces actions and not changes.
4. Check the deadline against the risk: an action that prevents data loss and one that improves a dashboard do not share a date. Anything that mitigated the root cause should have landed before the next release that touches the same area.
5. Check the verification: the person who closes the action is not the only one who checks it, and the evidence is a link rather than a sentence. An action closed with "done" and no link is unverified.
6. Check the actions that were dropped: what was decided not to do, by whom, and with what accepted risk. A silently dropped action is a risk nobody owns.
7. Check that the action set is not only detection: if every action is a new alert and none changes the system, the next incident will be caught faster and happen again.
8. Return `action | source incident | owner | due | evidence | status | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not close someone else's action.

## Worked checks

- The same action, "add a timeout to the payment client", appears in the notes for three incidents over eight months. All three are marked done and the client still has no timeout.
- An action reads "improve monitoring" with no owner, no date and no metric. It cannot be verified or closed, and it will be copied into the next review.
- An action is closed with "done" and no link. The change was reverted two weeks later for an unrelated reason, and nobody noticed that the protection was gone.
- Every action from the last review is about alerting and none changes the retry behavior that caused the incident. The system will fail the same way, faster to detect.
