---
name: flaky-test-triage
description: Diagnose a test that passes and fails on the same code before retrying it away. Separate order dependence, time, randomness, shared state and a real product race, and say which evidence identifies the cause.
---

# Flaky Test Triage

Use on a test that fails intermittently, before adding a retry, and when a suite is trusted less than it should be. This finds the cause of one flaky test. It does not rewrite the suite.

1. Establish that the test is the problem and not the product: the failure rate on the same commit, whether it fails on a clean checkout, and whether it fails on one machine or everywhere. A test that fails only in CI is evidence about the environment, not proof of flakiness.
2. Read the failure rather than the retry count. A timeout, an assertion on a different value and an exception are three different bugs, and a retry that hides them makes all three harder to find.
3. Test order dependence: run the test alone, run it after each of its neighbours, and run the suite in a random order with a recorded seed. A test that passes alone and fails in the suite depends on state another test leaves behind, or leaves state that breaks the next one.
4. Test time dependence: a fixed clock, a timezone other than the developer's, a run near midnight, month end or a leap day, and a duration assertion with a tight bound. Freeze the clock instead of widening the assertion.
5. Test randomness and data: an unseeded random, a generated id used as an ordering key, map iteration order, a query without a deterministic `order by`, and a fixture whose dates age out. A failure that changes with the seed or the day belongs to this class.
6. Test shared resources: a fixed port, a shared schema, a temp path two tests use, a singleton in the application under test, and a mock one test leaves configured. Running the suspect test in parallel with itself confirms the last one.
7. Test waits: a `sleep` instead of a condition, a fixed timeout on a network call, and an assertion that runs before an asynchronous write is visible. Replace the sleep with a wait on the condition the test actually needs.
8. Return `test | failure signature | evidence gathered | class | fix | confidence`. Label each finding `confirmed`, `possible` or `not checked`. Do not call a test fixed because it passed once after a retry.

## Worked checks

- The test passes alone and fails when it runs after `test_checkout_flow`, which leaves an authenticated session in a module-level variable. The evidence is the neighbour, not the failure message.
- A duration assertion expects a call under 50 ms and fails on the CI runner about once in twenty runs. The bound is the bug: assert on the behaviour, and keep a separate performance budget if timing matters.
- A generated order id breaks ties in a list assertion, and the database returns rows in a different order after a vacuum. Add a deterministic `order by` to the query or sort the assertion.
- The test passes with retries enabled and fails on the first attempt in about a third of runs, which is the product returning a stale read after a write. The retry hid a real race, and the fix belongs in the code.
