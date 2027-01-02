---
name: microcopy-review
description: Review the small words in an interface: button labels, field labels, empty states, confirmations and errors. Check that every label names an outcome, that verbs match what happens, and that the Hebrew addresses the reader correctly.
---

# Microcopy Review

Use before a release, on a flow that confuses people, and after a copy pass done by whoever had time. This reviews the words everywhere in the interface; whether an error tells the user what to do next belongs to the error message review.

1. Walk the flow and collect every string a user reads: buttons, labels, hints, headings, empty states, confirmations, errors and the title of each screen. Group them by screen.
2. Check that a button says what it does: a verb and an object in the user's words, the same word for the same action across the product, and no "אישור" or "המשך" where "שמור שינויים" or "שלח הודעה" is what happens.
3. Check the destination: the label of the next screen or the confirmation matches the button that led there. A button that says "שלח" and a toast that says "נשמר" is two different promises about one action.
4. Check the field labels: a label that names the content, a hint that gives the format when the format is not obvious, and no label that repeats the placeholder word for word.
5. Check the empty state: it names what is missing, why, and the one action that fills it. "אין נתונים" teaches nothing.
6. Check the Hebrew address: consistent gender and number for the reader, no accidental masculine plural for a single person, and the same register throughout rather than one formal screen and one slangy one.
7. Check the length: a button that wraps to two lines, a tab label that clips, and a sentence that runs three lines where one would do. Read each string at phone width, not in the file.
8. Return `where | current text | problem | proposed text`, label each finding `confirmed`, `possible` or `not checked`, and keep the proposal in the product's voice rather than rewriting the product's personality.

## Worked checks

- Every dialog has a primary button labeled "אישור", including a destructive delete, so the user cannot tell what they are agreeing to. Name the action: "מחק שיחה".
- The save button says "שלח" and the confirmation says "הטיוטה נשמרה", so the user believes a message was sent when it was only saved. One action, one promise.
- An empty roster shows "אין נתונים" with no action, so a new user has no idea whether to add agents or wait for them. Name what will appear and offer the action that creates it.
- The same flow addresses the user in the masculine plural and then in the feminine singular, so the product reads as written by three different people. Pick one address and apply it everywhere.
