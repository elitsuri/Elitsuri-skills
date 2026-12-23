---
name: spreadsheet-formula-review
description: Review formulas in a spreadsheet before trusting a total or copying a calculation through a range. Check reference movement, range boundaries, hidden rows, null and error behavior, and expected results against small independent examples. Do not edit the source workbook.
---

# Spreadsheet Formula Review

1. Name the output cells, workbook revision, spreadsheet engine and rule the formula should compute. Clarify which rows count (hidden, filtered, canceled, future rows), expected units, blank versus zero, and rounding point. Capture formula text as well as displayed values. A cached value or formatted zero is not proof that the formula recalculated.
2. Trace references in the first, middle and last relevant rows. Compare each formula's intended offset and anchors, including mixed references, text-built references, structured tables, and references to other sheets. Treat exceptions such as a subtotal row as deliberate only when there is evidence. Check what happens when one new row is added; some ranges expand, others do not.
3. Check range boundaries and criteria. Look for header or subtotal rows included again, missing endpoints, filtered-out records still counted, and dates on both sides of the cutoff. A range-wide replacement is not an acceptable fix for one unexplained exception.
4. Independently compute results for a normal row, the boundary most likely to fail, and a blank/error case when the workbook allows it. Distinguish input types (`0`, blank, empty text and error), and check whether a fallback hides missing inputs. Use the workbook's actual engine and locale for any test formula. Test only in a blank scratch workbook with invented inputs. Do not enable macros, external links or connections to recalculate untrusted sheets.
5. Compare predicted and observed values at the required precision. Classify a cell or range as `matches reviewed cases`, `mismatch`, or `unverified`. Record the smallest proposed correction and how to retest the first, last and next-added row. The original workbook is unchanged.

Output: `Cell or range | intended rule | reference or inclusion check | expected/observed | verdict | smallest correction and retest`.

See [review cases](examples/scenarios.md).
