---
name: data-export-review
description: Review the export a product offers its users. Check that the file matches what is on screen, that Hebrew survives the encoding, that dates and numbers keep their type, and that a large export does not die silently.
---

# Data Export Review

Use on any screen with an export button, and before handing a file to someone outside the product. This reviews the file a user downloads from the product; validating a CSV before importing it into a system is a separate gate.

1. Write what the person does with the file: opens it in Excel, imports it somewhere, sends it to an accountant. That decides the format, the encoding and whether the columns are for humans or for machines.
2. Check the scope: does the export contain what is on screen, the filtered set, or everything. A button labeled "export" next to a filtered table that exports all rows is a data leak waiting to be forwarded.
3. Check the Hebrew and the encoding: UTF-8 with a BOM for Excel, a comma or a semicolon delimiter that Excel in the user's locale actually expects, and quotes around any field containing a delimiter, a newline or a quote.
4. Check the types: dates as ISO rather than a display string, numbers without thousands separators, currency in its own column rather than inside the number, and leading zeros preserved as text.
5. Check the columns: a header row with the same labels the user sees, a stable order, and no internal ids or fields the screen never showed. An export that reveals hidden columns is a security review finding, not a formatting one.
6. Check the filename: the product, the dataset, the filters and the date, in a form that survives a Windows filesystem, with Hebrew preserved rather than transliterated away.
7. Check the large export: what happens past a few thousand rows, whether the browser builds the whole string in memory, and whether the user sees progress or a silent failure when it dies.
8. Return `field or behavior | what the file contains | what the user expects | fix`, label each finding `confirmed`, `possible` or `not checked`, and open the produced file in a spreadsheet before reporting it as correct.

## Worked checks

- The export writes UTF-8 without a BOM, so every Hebrew name opens as mojibake in Excel on Windows. Add the BOM, or offer xlsx.
- The export ignores the active filter and dumps all 12,000 rows, so a user who filtered to their own team sends the whole company to a customer. Export the current result set, and say so in the button.
- Dates are exported as the display string "31/12/2026", which Excel reads as text or as the wrong date depending on locale. Export ISO dates and let the spreadsheet format them.
- The export builds the entire CSV as one string in memory and dies silently at about 40,000 rows, leaving an empty file. Stream it, or cap the range and tell the user what was exported.
