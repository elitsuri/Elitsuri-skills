---
name: interface-guidelines-audit
description: Audit a rendered interface or its components against a fixed set of interface rules covering names, focus, forms, interaction semantics, copy and layout, and report each violation with the exact line and a concrete fix.
---

# Interface Guidelines Audit

Use before a release, after a component library change, or when several screens have drifted apart. This is a rules audit with a fixed checklist, not a design critique. Adapted from Vercel's Web Interface Guidelines (github.com/vercel-labs/web-interface-guidelines, MIT).

1. Fix the scope and the rule set before looking: which routes or components, which version of the rules, and who reads the output. An audit without a scope becomes a list of opinions.
2. Names and semantics: icon-only buttons need an accessible name, form controls need a label, images need `alt`, decorative icons need `aria-hidden`, and semantic elements come before ARIA.
3. Focus: every interactive element shows a visible focus ring, `outline: none` without a replacement is a defect, `:focus-visible` beats `:focus`, and sticky chrome must not cover the focused element.
4. Forms: correct `type` and `inputmode`, `autocomplete` and `name` on inputs, errors next to the field that failed, no paste blocking, and a submit that reports why it did not go through.
5. Interaction semantics: a button for an action and a link for navigation, a keyboard handler on anything clickable that is not a button, and no click handler on a bare element.
6. Copy: labels in the user's words, error text that says what to do next, and no placeholder standing in for a label.
7. Layout: no horizontal scroll at 320 pixels, tap targets at 44 pixels, and no shift when a font loads or a banner appears.
8. Return `file:line | rule | violation | why | fix`, quote the exact line, and separate must-fix from should-fix. Label each finding `confirmed`, `possible` or `not checked`, and name the route and viewport where you saw it.

## Worked checks

- An icon-only search button has no `aria-label`, so a screen reader announces "button" three times in the header. One label on the shared component fixes all three.
- A dialog sets `outline: none` on its close button and adds no ring, so keyboard focus vanishes inside the dialog. `:focus-visible` with a ring restores it.
- A phone field is `type="text"` with no `inputmode`, so a phone shows the full keyboard for a number. `type="tel"` with `autocomplete="tel"` is the fix.
- A save confirmation appears as a toast with no live region, so a screen reader user is told nothing. `role="status"` on the toast region announces it without stealing focus.
