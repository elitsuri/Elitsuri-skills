---
name: modal-overlay-review
description: Review dialogs, sheets and overlays as a place a person can get stuck. Check what opens them, focus capture and return, escape and backdrop behavior, scroll lock, stacking, and the mobile version of the same dialog.
---

# Modal and Overlay Review

Use on any dialog, bottom sheet, drawer, command palette or lightbox, and after a report that something "opened twice" or "will not close". This reviews the overlay as a surface; tab order across a page, skip links and focus visibility belong to the keyboard flow review.

1. List every overlay the product can open, what triggers each one, and whether it holds a decision, a form, a detail view or just information. Information that needs no decision rarely deserves an overlay.
2. Check what opens it: a real button rather than a click handler on a container, a keyboard path, and no overlay that opens on hover or on a stray click outside a control.
3. Check focus on open: focus moves into the dialog, lands on the first meaningful control or the dialog itself, and the rest of the page is inert. A dialog a keyboard user can tab out of is a decoration over a page they cannot see.
4. Check focus on close: focus returns to the control that opened it, not to the top of the page. That return is the difference between a dialog and a trap.
5. Check dismissal: escape closes it, the backdrop click closes only non-destructive dialogs, a close control is always visible, and a dialog that must be answered explains why it cannot be dismissed.
6. Check scroll and layout: the page behind does not scroll, the dialog scrolls internally with its header and footer fixed, and on a phone the sheet sits above the keyboard and inside the safe area.
7. Check stacking: two dialogs open at once, a confirm on top of a form, a toast over a dialog. One overlay at a time is a rule, and the toast layer must sit above the dialog layer in the z-index scale.
8. Check what is announced and restored: the dialog has a name and a role, the content behind is hidden from assistive technology, and closing it does not lose the form the user was filling.

## Worked checks

- A settings dialog traps nothing, so tabbing past its last control lands on the page behind it while the dialog still covers the screen. Trap focus inside and make the background inert.
- Closing the dialog returns focus to the document body, so the next tab starts at the top of the page instead of the button that opened it. Store the opener and restore focus on close.
- A destructive confirm closes on backdrop click, so a tap outside deletes the record without a decision. Backdrop dismissal belongs only to dialogs that lose nothing.
- The page behind a dialog keeps scrolling on a phone, so the content under the sheet moves while the user drags the sheet. Lock the body scroll and scroll the dialog instead.
