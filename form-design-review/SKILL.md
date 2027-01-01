---
name: form-design-review
description: Review a form as a conversation with the person filling it. Check field order and grouping, when validation speaks, label and placeholder discipline, autofill, mobile keyboards, error recovery, and the destructive-action confirm.
---

# Form Design Review

Use on any form a person fills on a phone, and after the first report of "it lost my answers". This reviews the form as a flow; control names, focus rings and error association belong to the interface guidelines audit.

1. Write the path the person takes: how many fields, how many screens, and which fields they can only answer by leaving the app to look something up. Fields that need research belong on their own step.
2. Check field order and grouping: one topic per group, the fields in the order the person thinks about them, and optional fields either grouped at the end or marked as optional rather than marking every required one.
3. Check label and placeholder discipline: a persistent label above the field, a placeholder that is an example rather than the label, and a hint under the field when the format is not obvious.
4. Check when validation speaks: on blur for format, on submit for required, never on the first keystroke, and never clearing what the person typed. An error appears next to the field and moves focus to it.
5. Check autofill: `autocomplete` tokens for name, email, phone and address, a single-field one-time-code where a code is needed, and no field that refuses paste.
6. Check the mobile keyboard: the right `type` and `inputmode` per field, a numeric field that opens a numeric keypad, and a submit that stays above the keyboard.
7. Check the destructive and irreversible paths: a confirmation that names the object, a cancel that is the default focus, and a delete that is not a single tap next to a save.
8. Check the Hebrew and RTL details: right-to-left text with left-to-right numbers and emails inside the field, labels that do not wrap into a second line on a narrow screen, and error text that fits the field width.

## Worked checks

- A five-field signup validates the email on every keystroke, so the field turns red after the first character and the person learns to ignore the color. Validate on blur instead.
- The phone field is `type="text"`, so a phone opens the full keyboard for a number and the person mistypes the country code. `type="tel"` with `inputmode="tel"` is the fix.
- A form with nine fields puts the postal code before the street, so the person answers in the wrong order and backtracks twice. Order the address group the way it is written on an envelope.
- The delete button sits beside save with the same weight and no confirmation, so a thumb slip removes the record. Separate it, and confirm with the record's name.
