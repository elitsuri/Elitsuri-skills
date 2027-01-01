---
name: notification-toast-review
description: Review the transient messages a product shows: toasts, banners and inline confirmations. Check what earns a toast, stacking and timing, where it appears on a phone, how it is dismissed, and whether the message survives being missed.
---

# Notification and Toast Review

Use before shipping a flow that confirms actions, and when a product feels noisy or a confirmation keeps being missed. This reviews transient messages in the interface. Paging and on-call alerting is a separate review.

1. List every transient message the product can show, with what triggers it and what the user must do about it. A product with eleven toast triggers usually has one that matters.
2. Decide what earns a toast: an action with no visible result of its own. Anything whose result is already visible on screen does not need a message, and anything the user must act on does not belong in a toast.
3. Check stacking and timing: one toast at a time, a queue rather than a pile, four to six seconds for a short confirmation, and no auto-dismiss for anything with an action or an error.
4. Check position on a phone: above the bottom bar and inside the safe area, not under the thumb or behind the keyboard, and never covering the control the user just pressed.
5. Check dismissal: a close control that is reachable, a swipe that matches the platform, and a hover-to-pause that also works on touch. A toast that cannot be dismissed is a modal with worse manners.
6. Check what happens when it is missed: a message that carried information must still be findable afterwards, in a log, a status line or the item itself. A confirmation that exists only for four seconds is not a record.
7. Check the words: one sentence, the object named, and the result stated. "Saved" is a shrug; "Deal moved to Won" tells the user what changed.
8. Return `message | trigger | what is wrong | fix`, label each finding `confirmed`, `possible` or `not checked`, and say which viewport and keyboard state you tested it in.

## Worked checks

- A save confirmation appears at the bottom center of a phone screen, directly over the tab bar and under the home indicator. Place it above the bar inside the safe area.
- Three toasts stack upward and each lasts four seconds, so a burst of actions leaves a column covering half the screen. Queue them one at a time with a shared timer.
- An error toast dismisses itself after four seconds and carries the only explanation of a failed action. Errors stay until dismissed, and the reason also lands next to the control that failed.
- Every list refresh shows "Updated", which the user can already see, while a message that failed to send shows nothing. Invert it: silence for the visible result, a persistent message for the invisible failure.
