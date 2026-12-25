---
name: localization-placeholder-check
description: Review translated application messages for broken placeholder names, incompatible formatting, missing plural or select branches, and fallbacks. Use when editing or importing translation catalogs before release. This is a message-contract review, not a translation or layout review.
---

# Localization Placeholder Check

A translation can read well and still fail at runtime. Review the contract between each message and the code that fills its placeholders.

1. Identify the exact catalog revision, languages, message IDs, formatter, and caller that provides the values. Record the expected argument names and types. Verify how the formatter handles escaping, plural categories, and missing translations. If the formatter or caller is unknown, mark compatibility unverified rather than assuming braces work the same everywhere.
2. Compare the edited catalogs with the source by stable message ID. Use the application's parser or a trusted parser for the same format; a brace-counting regular expression is not enough. Check parsing, required arguments, types, selectors, and escaped literals. Named arguments may move as grammar requires. Repetition or omission can be valid only where the product contract allows it. Keep positional arguments in the supported order unless the formatter provides explicit indices.
3. Check plural and select branches against the target locale and the actual values the caller supplies. Do not copy the source locale's plural categories blindly. For ICU MessageFormat, check the required `other` branch, any explicit matches such as `=0`, and whether each path keeps the information users need. An argument set can match across the entire message even when one reachable branch drops a required value.
4. Format a few invented cases in a scratch environment with the approved formatter. Use distinguishable values so swapped fields are obvious. Test a normal case, a locale-relevant plural or select boundary, and the documented behavior when one key or value is missing. Record which locale and fallback actually produced each result. Keep translations as data; do not evaluate them as code or place rendered markup into a live page.
5. Report `locale | message ID | triggering values | expected | observed | next action`. Classify `compatible in reviewed cases`, `contract break`, `policy decision`, or `unverified`. Propose the smallest catalog or caller change. If editing was requested, apply it and rerun the failing case and one unchanged locale; otherwise leave source files unchanged.

## Worked checks

- Source `Moved {item} to {folder}` and translation `In {folder}: {item}` both work with named arguments. `In {destination}: {item}` does not match a caller that supplies only `item` and `folder`.
- A plural notification must show the pickup location for every count. Its `other` branch contains `{location}`, but its explicit `=0` branch omits it. Treat the zero case as a contract break even if an overall argument inventory shows `location`.
- A missing translation renders fluent text from the default language. Record that fallback as observed and check whether it is permitted for this screen; a successful render is not proof the target catalog is complete.
