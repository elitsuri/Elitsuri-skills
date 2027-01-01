---
name: keyboard-shortcuts-review
description: Review keyboard shortcuts as a feature people can find and trust. Check discoverability, conflicts with the browser and the operating system, scoping to the right context, input fields that swallow keys, and the mobile story.
---

# Keyboard Shortcuts Review

Use when a product adds a command palette, a shortcut set or single-key navigation. This reviews shortcut keys as a feature; tab order, focus visibility and skip links belong to the keyboard flow review.

1. List every shortcut: the key, the context it applies in, what it does, and whether the same key does something different on another screen. A shortcut that changes meaning per screen is a trap unless it is scoped visibly.
2. Check for conflicts: browser shortcuts (Cmd or Ctrl with W, T, N, L, R, F, and the number keys), operating system shortcuts, screen-reader keys, and single letters that collide with typing. Overriding a browser shortcut usually fails silently.
3. Check the scoping: a shortcut fires only when its context is active, never while the focus is in a text field, and never while a dialog has focus for something else.
4. Check discoverability: a shortcut list reachable from the UI, the key shown next to the menu item it duplicates, and a hint on the control for the one or two that matter most.
5. Check the command palette, if there is one: it opens with a shortcut that does not conflict, it searches actions rather than only navigation, and it shows the shortcut for each action so the palette teaches itself.
6. Check the input field exception: typing "j" in a search box must type j, escape closes the palette or the dialog first, and a modifier-less letter shortcut is disabled while any editable element has focus.
7. Check the mobile story: a shortcut-only feature is unreachable on a phone, so anything that exists only as a key combination needs a visible control or a menu entry.
8. Return `shortcut | context | what goes wrong | fix`, label each finding `confirmed`, `possible` or `not checked`, and state the operating system and browser you tested in.

## Worked checks

- Pressing "n" anywhere in the app opens a new message composer, including while the user is typing in the search field, so every search containing an n opens a dialog. Ignore shortcuts while an editable element has focus.
- The palette opens with Cmd or Ctrl with K, which the browser already uses for the address bar in some configurations, so the palette sometimes never appears. Pick a combination the browser leaves alone.
- The shortcut list lives in a help page nobody opens, and no menu item shows its key, so the shortcuts are effectively secret. Show the key beside each menu action.
- The whole interface is navigable with J and K, which is unreachable on a phone, and the mobile build has no equivalent control. Add a visible next and previous control.
