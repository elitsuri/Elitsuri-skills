---
name: keyboard-flow-review
description: Test whether a person can complete a specific web workflow without a mouse. Check focus order and visibility, control activation, validation recovery and focus return using real keyboard input in a safe preview.
---

# Keyboard Flow Review

1. Pick one named workflow, browser, starting state and expected outcome. Use a preview with fake data and no live submit, purchases, messages or account changes. State any route you cannot exercise safely.
2. Begin with focus at the normal page entry. Move forward with Tab and backward with Shift+Tab. For each meaningful step, record the key, the visible focus indicator and the next target. Check whether the target is visible and unobscured, even inside scrolling panels or under sticky headers. Inspect rendered pixels; a reported focused element is not enough.
3. Use the keys appropriate to each control: Enter for links; Enter or Space for ordinary buttons; the documented interaction for composite controls such as tabs and menus. Do not assume every item in a menu should be a Tab stop. Check that disabled actions do not fire. If a modal opens, check initial focus, whether keyboard navigation stays inside while it is modal, and whether close restores focus to the trigger or another logical control if the trigger is gone. Test Escape when the design supports dismissal.
4. Try a validation error and a retry. Record how a keyboard user discovers the error, reaches the affected input and resumes. Also check a dynamic update where the focused control disappears. If the pointer or a script rescues you, mark that attempt failed and restart from the last reproducible state. Do not announce screen-reader compatibility from a keyboard-only pass.
5. Report `step | key sequence | expected focus or action | observed | impact | retest`. Mark the flow `passed in reviewed environment`, `blocked`, or `not tested`; prioritize blockers that prevent completion ahead of awkward but recoverable order. Attach sanitized evidence when allowed; leave accounts and data unchanged.

## Worked checks

- Save in a demo modal opens and closes correctly with Enter, but focus lands on the page body. The next Tab jumps to the header instead of resuming the task. Record the exact recovery sequence and retest focus return after close.
- A floating footer covers the field that receives focus after validation. The DOM names the correct field, but the keyboard user cannot see where to type. Record the visibility failure with a screenshot at the tested viewport.
- An arrow-key tab strip has one tab stop, arrow navigation changes the active tab as designed, and Tab continues into the panel. This is not a failure merely because inactive tabs are not all in the Tab sequence.
