---
name: test-fixture-realism-check
description: Review the fixtures a test suite runs on before trusting its green result. Compare their shape with production data, find the branches the fixtures can never reach, and check that no real personal data was copied in.
---

# Test Fixture Realism Check

Use when tests pass but production breaks, before adding tests for a bug that only appears with real data, and when a fixture set is about to be shared or committed. This reviews the data the tests run on, not the tests themselves.

1. State what each fixture set is for and which tests consume it. A fixture that exists to render a screen and a fixture that stands in for production data have different requirements, and mixing them hides which one a test depends on.
2. Compare the shape rather than the values: field names, types, nullability, maximum lengths, character sets, numeric precision and timezone offsets. A fixture where every field is populated hides every null-handling bug in the code that reads it.
3. Check the edges production has and fixtures usually do not: empty strings and empty collections, a null in every nullable column, names with combining characters and right-to-left text, emoji in free text, a value at the column's maximum length, zero and negative amounts, a timestamp in another zone, and a leap-day date.
4. Check the distribution: enum values that never appear are never rendered, a three-row fixture never triggers pagination, and a fixture where every record has an owner never exercises the unowned path.
5. Check the clocks: fixtures built with the current time hide time-dependent bugs, naive timestamps hide offset bugs, and a fixture dated in the past can fail a test next year. Pin the clock in the fixture, not in the assertion.
6. Check the relational shape: one parent with one child never tests the query that returns many, and no orphans never exercises a left join. Build the smallest fixture that still reaches the branch under test.
7. Check that the fixtures are not copied production data. If they are, personal data is in the repository and in every clone and backup; replace it with generated values that keep the shape.
8. Return `field or relationship | production shape | fixture shape | branch not covered | fix`. Label each finding `confirmed`, `possible` or `not checked`. Change the fixture, not the code under test, unless the test itself is wrong.

## Worked checks

- Every fixture row has a non-null `phone` and `address`, so the null-handling branch in the profile screen has never run. Add rows with nulls instead of adding a rule to the code.
- A fixture name is `Test User` in Latin characters only. A combining accent, a right-to-left name and an emoji each break the layout the tests claim to cover.
- Fixtures are generated with the current time, so a test that asserts "created this month" passes today and fails on the first of next month. Pin the clock.
- A fixture has one customer with one order, so the list endpoint is only ever tested with a single row and pagination has never run. Add a second page of rows to the fixture that feeds that test.
