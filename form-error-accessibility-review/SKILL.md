---
name: form-error-accessibility-review
description: Review how a form reports and announces its errors to a screen reader and to a keyboard user. Check the association between error and field, the announcement, the focus move, and the summary at the top.
---

# Form Error Accessibility Review

Use before shipping a form with validation, and after a report that someone could not tell what went wrong. This reviews how errors reach assistive technology; field order, validation timing as a design choice and the submit path belong to the form design review.

1. Submit an empty form with a screen reader running and listen to what happens: whether anything is announced, where focus lands, and how long it takes to find the first problem.
2. Check the association: each error is tied to its field with `aria-describedby` and the field carries `aria-invalid="true"`, so the message is read when the field is focused rather than floating somewhere on the page.
3. Check the announcement: the error text is in a live region, or focus moves to the first invalid field so the message is read with it. A red border and a message that is never announced is an error only sighted users get.
4. Check the focus move: on submit, focus goes to the first invalid field or to an error summary, not to the top of the page and not nowhere.
5. Check the summary: a list of the errors at the top with links to each field, useful for a long form, and absent for a three-field form where it is noise.
6. Check the label and the message: the error names the field and says what to do, the label is programmatically associated, and the message is not replaced by a placeholder that disappears.
7. Check the timing: validation that fires while the user is still typing interrupts a screen reader mid-word, and an error that appears and disappears on each keystroke is never announced coherently.
8. Return `field | what is announced | what a sighted user sees | fix`, label each finding `confirmed`, `possible` or `not checked`, and name the screen reader and browser you tested with.

## Worked checks

- The form marks invalid fields with a red border and a message under the field, and a screen reader announces neither, so the user submits and hears nothing. Add `aria-invalid` and `aria-describedby` to the field.
- On submit the page scrolls to the first error but focus stays on the submit button, so a keyboard user tabs forward from the bottom of the form. Move focus to the invalid field.
- A summary lists four errors as plain text with no links, so a user with a screen reader must search the form for each one. Make each entry a link to its field.
- Validation runs on every keystroke, so each letter announces a new error and the message is cut off before it finishes. Validate on blur.
