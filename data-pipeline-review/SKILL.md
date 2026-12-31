---
name: data-pipeline-review
description: Review a batch or streaming data pipeline before trusting its numbers. Check the grain, the write mode, late and out-of-order data, schema drift, the backfill and what alerts on freshness.
---

# Data Pipeline Review

Use before a pipeline goes live, after a dashboard number moved for no reason, and when a source system changes. This reviews one pipeline's correctness. It does not tune the warehouse.

1. Write down the contract: the source, the grain of one row, the target table, the freshness promised and who consumes it. A pipeline with no stated grain produces duplicates nobody notices until a dashboard doubles.
2. Check the write: an upsert on a stable key rather than an append or a full overwrite, a dedupe rule where the source can repeat a record, and a transaction boundary so a partial batch does not commit half a table.
3. Check late and out-of-order data: a watermark or lookback window that reprocesses recent partitions, and a rule for a record arriving after the window closes. A pipeline that only takes "new" records drops the late ones silently.
4. Check schema drift: what happens when the source adds a column, changes a type, or stops sending an optional field. Failing on every change pages nightly; coercing silently corrupts.
5. Check the backfill: how a historical rerun is triggered, whether it is idempotent, whether it can run beside the live job, and how long it takes. A backfill nobody has run is a plan, not a capability.
6. Check failure handling: retries that reuse the same key, a dead-letter path for records that cannot be parsed, and an alert on freshness or row count rather than on the job's exit code.
7. Check cost and volume: partition pruning on the read, the number of files written, and the join that shuffles everything. A pipeline whose cost doubles after a schema change is a finding.
8. Return `stage | contract | failure mode | evidence | fix`. Label each finding `confirmed`, `possible` or `not checked`. Do not rerun a production pipeline to test it.

## Worked checks

- The job appends every run to the target and the dashboard sums the column. A rerun after a failure doubles yesterday's revenue, and the rerun is the normal recovery path.
- The pipeline reads only records newer than the last watermark. A payment arriving two days late is never processed, so the number is quietly wrong rather than visibly missing.
- A source adds a nullable column and the loader fails on the schema mismatch every night until someone edits the config. The fix is explicit handling of added and missing columns, not a longer timeout.
- The backfill script has never run at production volume. It scans the whole table per day of history and nobody knows whether it can be stopped once started.
