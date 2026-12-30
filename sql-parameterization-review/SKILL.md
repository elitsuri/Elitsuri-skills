---
name: sql-parameterization-review
description: Review how a query is assembled before it reaches the database. Find values interpolated into SQL, identifiers that cannot be parameterized, and the list, pattern and ordering cases that quietly bypass binding.
---

# SQL Parameterization Review

Use on a new data path, when a report or admin tool adds a query, and before a security review of a data layer. This reviews how statements are built. It does not run an attack against a live database.

1. Find every place a query is assembled: string interpolation, concatenation, template literals, ORM raw fragments, query-builder escape hatches, dynamic stored procedures, and reporting tools that accept a query.
2. Check the values: they must go through bound parameters, not string formatting. Confirm the library's placeholder syntax and that the driver is not doing client-side substitution behind the call.
3. Check the identifiers: a table or column name from input cannot be a bound parameter, so it needs an allowlist mapping, never quoting. The same applies to sort direction and sort column in `ORDER BY`.
4. Check the list cases: an `IN` clause built by joining values, a batch insert, and a `LIMIT` or `OFFSET` taken from input. Each needs binding, or a numeric cast with explicit bounds.
5. Check pattern matching: a user value containing `%` or `_` changes a `LIKE` pattern, so escape the wildcards and state which escape character the query uses. Check second-order cases where a value is escaped on write and concatenated on read.
6. Check what leaks through errors and logs: a database error echoed to the user, a statement with values written to the log, and a stack trace that includes the query.
7. Check the guards: a linter rule for the pattern, a test that sends a quote and a comment marker through each endpoint, and a review checklist. One payload on one endpoint is a start, not proof that every path binds.
8. Return `location | how the query is built | input source | class | fix`. Label each finding `confirmed`, `possible` or `not checked`. Do not run an attack payload against production.

## Worked checks

- `f"SELECT * FROM users WHERE email = '{email}'"` interpolates a request value into the statement. Bound parameters are the fix; escaping the value by hand is a different bug waiting to happen.
- `ORDER BY {sort}` cannot be parameterized, because a bound placeholder is quoted as a string literal and sorts nothing. Map the input to an allowlist of column names plus a direction.
- `WHERE name LIKE '%{term}%'` lets a term containing `%` match every row, and a term containing the escape character breaks the pattern. Bind the value and escape the wildcards inside it.
- A value is escaped when stored and concatenated unescaped when it is read back into a report. It was safe for the query that wrote it and is not safe for the one that reads it.
