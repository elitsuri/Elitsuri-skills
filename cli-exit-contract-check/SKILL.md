---
name: cli-exit-contract-check
description: Review a command-line change for compatibility with scripts that consume its exit status, standard output, standard error, or output files. Use before changing parsing, quiet mode, error handling, or machine-readable output.
---

# CLI Exit Contract Check

A message that looks correct in a terminal can still break a script. Check the process status, both streams, and any promised files separately.

1. List the invocations real callers use, including flags and input form. Record the documented meaning of each relevant exit status and what goes to stdout versus stderr. If documentation and the current release differ, show both and ask which callers must keep working. Do not bless an accidental contract or declare an intentional break compatible.
2. Run the supported baseline and candidate with the same small fixture, in separate disposable directories. Use explicit argument arrays, not shell interpolation. Capture exit status, stdout and stderr directly from each process, with the same locale and terminal mode. Pin versions or revisions. Stub out external services and disable real writes or network calls. Record a timeout or a missing binary as a harness problem, not an application exit code.
3. Pick cases that exercise different caller decisions: normal success, valid empty result, invalid usage, missing input, and an applicable partial failure. Include quiet or machine-readable mode when present. Compare documented exit codes exactly. Parse structured stdout using the actual consumer's parser where practical; only demand byte identity where a caller or spec depends on it. Check stderr separately, and inspect the scratch directory for unexpected or partially written artifacts.
4. Replay one real caller pattern with invented data, such as branching on 'no results' or reading JSON from stdout. Identify the first point it misbehaves. If a caller pipelines into another command, ensure the observation captures the producer status rather than mistaking the last pipeline stage's success for tool success.
5. Report `invocation | fixture | contract source | baseline | candidate | caller impact | result`. Classify each case `compatible`, `regression`, `intentional break pending rollout`, or `unverified`. For a break, propose the smallest compatibility fix or a migration note. Do not alter callers during the review.

## Worked checks

- `report --json` exits 0 and emits valid JSON in the baseline. The candidate exits 0 but adds a progress line to stdout. The parser fails: regression. Recheck stdout with the parser after moving progress to stderr, and check the documented quiet-mode behavior separately.
- `find-item` documents status 1 for no matches and 2 for bad flags. The candidate returns 0 for no matches and writes nothing. A caller using status 1 to skip a task now enters its success path: regression, despite both versions showing no rows.
- `render` times out in the harness before it can return. Report unverified, not exit 124 unless the process itself actually returned 124. Check separately that the harness cleaned up its scratch directory.
