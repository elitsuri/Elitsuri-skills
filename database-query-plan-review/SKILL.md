---
name: database-query-plan-review
description: Read a query plan before adding an index or blaming the database. Compare estimated with actual rows, find the scan, join or sort that dominates the time, and say what to change and what to measure afterwards.
---

# Database Query Plan Review

Use on a slow query, before adding an index, and when a plan changed after a deploy or a data growth. This reads one query's plan. It is not a schema review and it does not tune the server.

1. Get the plan for the actual query with the real parameters, and the actual execution statistics where the engine can produce them (`EXPLAIN ANALYZE` on PostgreSQL, the JSON plan or optimizer trace on MySQL). A plan without actual rows is a guess about a guess.
2. Read the plan from the inside out and find the node that dominates the time, not the node that looks worst. A sequential scan of a small table is fine; a nested loop whose inner side runs 200,000 times is not, even when every node is an index scan.
3. Compare estimated with actual rows at each node. A ratio around ten or more, or a plan built on an estimate of one row that returns 100,000, means the statistics are stale or the predicate is not sargable, and every decision above that node was made on bad information.
4. Check the access path against the predicate: a filter on a function of the column (`where lower(email) = ...`), an implicit cast, a leading wildcard in a `LIKE`, or a comparison across types all prevent an index from being used. Fix the predicate before adding an index.
5. Check the joins: join order, an index on the inner side's join key, and whether the planner chose a nested loop because it expected few rows and then repeated it for many. A hash join spilling to disk is a memory question, not an index question.
6. Check sorts, aggregates and limits: a sort spilling to disk, a `distinct` over a wide row, an `order by` with no matching index under a `limit`, and a `limit` that does not reduce the work because the sort happens first.
7. Write down what the change should do to the plan, then measure again with the same parameters: the node type at the hot spot, actual rows, total time and buffer reads. An index that is added and never checked is an assumption with a maintenance cost.
8. Return `node or predicate | estimated vs actual rows | time and buffers | why it is slow | proposed change | measurement after`. Label each finding `confirmed`, `possible` or `not checked`. Do not add an index without naming the query and the parameters it serves.

## Worked checks

- A plan estimates one row on a filter and returns 180,000, then runs a nested loop built on that estimate. The estimate is the finding: with better statistics the planner would likely choose a hash join, and an index on the inner side would make the wrong plan faster instead of right.
- `where lower(email) = $1` with a plain index on `email` uses a sequential scan, because the index is on the column and the predicate is on a function of it. An expression index or a normalized column is the fix; a second plain index is not.
- A query with `order by created_at limit 20` sorts 900,000 rows before taking 20 because no index matches the order. An index on `created_at` turns it into a top-20 read; the limit alone does nothing.
- A sequential scan of a 400-row lookup table costs nothing and shows up in every plan. Report it as not a finding, so the real hot spot is not buried.
