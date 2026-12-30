---
name: test-coverage-honesty-check
description: Check what a coverage number actually proves before it is quoted or gated on. Find assertion-free tests, excluded paths, untested error branches and a gate that a single well-tested module can pay for.
---

# Test Coverage Honesty Check

Use before quoting coverage in a report, before tightening a gate, and when a suite is green but the risky code is not exercised. This reads the measurement. It does not write tests.

1. Fix what the number measures: line, statement, branch or function coverage, which suite produced it, and which files are included. A number without those four cannot be compared with anything.
2. Check what the covered lines assert: a test that calls a function and asserts nothing raises the number and proves nothing. Look for tests with no assertion, assertions only on mocks, and snapshot tests that pass on any input.
3. Check the exclusions: files skipped in the config, inline no-cover markers, generated code, migrations and the entry point. An exclusion list that grew to keep a gate green is the finding, not the percentage.
4. Check branch coverage where it matters: error handling, retries, permission checks and fallbacks are usually the uncovered half. A file at 95 percent line coverage with every error branch untested is not tested.
5. Check the gate: which threshold, on which metric, and whether it fails a build or only reports. A gate on the project total lets one well-tested module pay for an untested one.
6. Check the delta: coverage on the changed lines rather than the whole repository, because a new file at 0 percent hides inside a project total of 80.
7. Check what never runs: skipped tests, tests retried until they pass, and tests that only execute in one environment. Each one is a line of coverage that does not exist on a normal run.
8. Return `area | metric and value | what it proves | what is not covered | gate | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not raise the number with assertion-free tests.

## Worked checks

- A module reports 92 percent line coverage and the eight uncovered lines are the error handler and the retry branch. The number is true and the risky code is the untested part.
- A test calls the export function and asserts only that no exception was raised. It covers 40 lines and proves the function runs, not that it exports the right rows.
- The coverage config excludes `src/legacy/**` after the gate started failing. The exclusion is the finding, not the percentage.
- The project total is 81 percent and the new payment module is at 12. A changed-lines gate would have caught that on the pull request.
