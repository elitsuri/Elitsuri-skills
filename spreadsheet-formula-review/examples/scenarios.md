# Spreadsheet review cases

All rows and values are fictional. Formula examples use English function names and comma separators.

## S1. The rate moved when the formula was copied

Rows 2 and 3 contain 10 and 20 study kits in `B2:B3`. The per-kit amount is 4 in `G2`; `G3` contains an unrelated 7. `C2` is `=B2*G2`; `C3` is `=B3*G3`. Outputs are 40 and 140; the expected values are 40 and 80. Report the missing anchor (`$G$2`) and retest a copy to row 4. Do not anchor the row's quantity.

## S2. A visually hidden value still enters the total

`B2:B4` contains 12, 8 and 5. Row 3 is excluded by a filter. `SUM(B2:B4)` returns 25, but the rule is to count visible rows only, so expected is 17. Test the proposed visible-only calculation with the filter off and then on again. If manually hidden rows are also excluded by the policy, test that separately in the documented engine.

## S3. Missing price became zero

A row has quantity 2 and a truly blank unit price. Its formula is `=IFERROR(B2*C2,0)`. It displays 0, but the rule is to flag an unpriced row. A different row with an explicitly approved numeric zero price should show 0. Test both, plus text in the unit-price field. The fix needs a missing/invalid-input rule; deleting only the error fallback can leave the blank-as-zero problem in place.
