---
name: hebrew-rtl-output-qa
description: Format and check Hebrew text mixed with English, numbers, links or code in chat, Markdown or HTML. Use for Hebrew right-to-left (RTL) output, complaints about swapped punctuation or unreadable identifiers, and review of bilingual copy. Distinguish text formatting from fixing the rendering application.
---

# Hebrew RTL Output QA

## 1. Identify the output surface

- For chat or unknown Markdown renderers, use short Hebrew paragraphs. Put a difficult left-to-right token, such as a URL, order ID, command or filename, on its own line. Avoid dense inline sequences and wide tables. Use inline code only if the renderer supports it and it helps; code formatting alone does not set direction.
- For HTML you control, declare both language and base direction, for example `<html lang="he" dir="rtl">`. Use `dir="ltr"` on tightly wrapped known LTR runs and `<bdi>` or `dir="auto"` for a tightly wrapped name whose direction is unknown. For a number-only token that must be LTR, set the direction explicitly. Use `start` and `end` for layout when the layout should mirror with direction. Do not use CSS alignment as a substitute for the text direction.
- For source code or machine-readable data, preserve logical character order. Do not inject directional markers into code, URLs, email addresses, identifiers or copied values. Escape literal text before inserting it into HTML. Do not reuse existing markup from untrusted content as markup.

## 2. Format without changing data

1. Copy exact tokens from the source and agree how to display any ambiguous date, currency or unit. Do not guess a timezone or reverse characters by hand.
2. Rewrite surrounding prose rather than touching the token. Prefer Hebrew labels before values. Keep a sign, amount and currency in one readable run, or label the unit separately if the surface scrambles it.
3. Check punctuation next to parentheses, slash-separated dates and mixed labels. If a plain-text renderer fails, put the token on a separate line; avoid invisible overrides as the default remedy. If invisible direction controls appear in an input, flag what you found instead of silently changing an identifier.

## 3. Verify two different things

- **Visual:** inspect the actual target if available. Check sentence ends, parentheses, minus signs, decimal separators and wrap on a narrow viewport. On a web page, also check likely reading order and link focus. If you cannot preview the target, say which surface is unverified.
- **Copy:** select and copy each critical token, then compare its exact characters with the source in a plain-text editor. A screenshot alone does not verify copy/paste.

Report `PASS on [surface]`, `REFORMATTED, target not previewed`, or `APP ISSUE SUSPECTED`. With an app issue, provide a short reproducible sample and the observed vs expected result. Do not say you fixed an app setting or installed support unless that change was made and checked.

See [examples and review cases](references/examples.md) for Hebrew samples and a small QA matrix.
