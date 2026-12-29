---
name: regex-safety-review
description: Review a regular expression that runs on untrusted input before it ships. Find catastrophic backtracking, unbounded repetition and denial-of-service exposure, and prove it with a timing measurement instead of an opinion.
---

# Regular Expression Safety Review

Use before shipping a pattern that runs on user input, headers, logs or uploaded files, and when a request that should be fast hangs. This reviews one pattern against the input it will actually see. It does not replace a linter, and a clean review is not proof that every input is fast.

1. Establish where the pattern runs and on what: a form field, a request header, a log line, a file, a whole document. A pattern that is fine on a 40-character field is a denial of service on a 4 MB body.
2. Look for the shapes that cause catastrophic backtracking: a quantifier applied to a group that itself contains a quantifier (`(a+)+`, `(a*)*`, `(\w+\s?)*`), two overlapping alternatives under one quantifier (`(a|ab)+`), a nested optional inside a repeat, and a repetition followed by a failing anchor at the end of a long input.
3. Check the engine, because the fix depends on it: a backtracking engine (PCRE, Python `re`, JavaScript, Java, .NET, Ruby) is exposed to the shapes above, while a finite-automaton engine (RE2, Go `regexp`, Rust `regex`, Hyperscan) runs in linear time and cannot backtrack catastrophically. Say which engine the code actually uses.
4. Check for unbounded repetition over untrusted length: `.*` between two anchors across a whole document, a lazy `.*?` that rescans to the end on every attempt, and a pattern applied to every line of a large file.
5. Prove it by measuring rather than reading: run the pattern on a short matching input, then on a longer input that almost matches and fails at the last character, and record both times. Time that grows faster than the input length is the finding, so give the two data points.
6. Check the mitigations that work: bound the input length before matching, remove the ambiguous nesting, replace the pattern with a parser or a linear scan where the grammar is not regular, and use a timeout only where the engine supports one. A timeout is a last resort, because the thread still burns the time.
7. Check how the pattern is compiled and used: a pattern built from user input without escaping, a compiled pattern rebuilt per request, and flags that change semantics (`DOTALL`, `MULTILINE`, Unicode case folding) so the pattern you tested is not the one that runs.
8. Return `pattern | engine | input source and maximum length | dangerous shape | measured times | risk | fix`. Label each finding `confirmed`, `possible` or `not checked`. Report the input length and the time for each measurement, not a general warning.

## Worked checks

- `^(\w+\s?)*$` on a 30-character string of word characters with a trailing `!` takes seconds, and doubling the length multiplies the time instead of adding to it. The nested quantifier is the shape; rewrite it without the inner repetition.
- `^(\d|\d\d)+$` on a run of digits followed by a letter takes about 2 ms at 20 characters, 27 ms at 26, 164 ms at 30 and over a second at 34. Each digit can match alone or as the first half of a pair, which is the ambiguity; the alternatives look harmless on their own.
- The same pattern under RE2 or Go's `regexp` finishes in microseconds on the same input, because the engine never backtracks. There the finding is about the engine, not the pattern, and rewriting it is optional.
- A pattern applied per line to a 200 MB log file with `.*` between two anchors rescans the rest of each line on every attempt. The per-line time looks small and the finding is the total: bound the line length or match only the prefix.
