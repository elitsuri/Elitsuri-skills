---
name: i18n-architecture-review
description: Review how an interface carries its strings before a second language arrives. Check externalized strings, Hebrew plural and gender forms, dates and numbers per locale, direction handling, text expansion, and the fallback chain.
---

# i18n Architecture Review

Use when a second language is planned, when Hebrew strings are scattered through components, or before a localisation pass. This reviews how the app stores and resolves its strings; producing one correct bilingual message for a person to read is the Hebrew RTL output review.

1. Inventory where strings live: a translation file, inline JSX, a constants file, and strings built by concatenation. Concatenation is the thing that breaks first, because word order differs between Hebrew and English.
2. Check the keys: semantic keys, not the English text as the key, and one string per concept rather than two that look similar today. A key that is a sentence cannot survive a copy change.
3. Check the Hebrew grammar the UI has to express: plural forms (one, two, many), gendered address ( masculine and feminine second person), and the construct forms that change a noun when a number precedes it. A `count + label` template fails on all three.
4. Check the message format: a real ICU-style message with a count and a select, not a ternary chain, and placeholders that name what they hold so a translator can move them.
5. Check dates, numbers and currency: formatted by locale at render time rather than stored formatted, a Hebrew calendar question answered explicitly, and prices with the right symbol and separator.
6. Check direction handling: the document direction set once, logical CSS properties in components, `dir` set on inputs that take identifiers, and no string that assumes the label comes before the value.
7. Check expansion: German and Russian run longer than Hebrew and English, so a button or tab that fits today can clip. Test with a string at 130 percent length and see what breaks first.
8. Check the fallback chain: what renders when a key is missing, whether a missing key fails a build or ships the key name, and whether a locale can be partially translated without the page breaking.

## Worked checks

- The app builds sentences as `count + " הודעות"`, which is wrong for one message and wrong again for two, because Hebrew has a dual form. An ICU plural with one, two and many branches is the fix.
- A greeting is stored as "ברוך הבא" with no gender variant, so half the users are addressed in the masculine. Store a select on gender rather than a single string.
- Dates are stored formatted in the API response, so a locale change cannot reformat them and a timezone is baked in. Store the timestamp and format at render.
- A tab label fits in Hebrew and clips in the 130 percent test, so the tab bar wraps and pushes the layout. Design the bar for expansion, not for the current string.
