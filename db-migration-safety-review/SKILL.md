---
name: db-migration-safety-review
description: Review one database schema migration before it runs against a live database. Check statement-level locking and table rewrites, ordering against the application deploy, backfill safety, reversibility and the verification plan.
---

# Database Migration Safety Review

Use before applying a schema change to a database that serves traffic, or when reviewing someone else's migration. This reviews one migration. It is not a capacity plan, an index-design review or a query-performance audit.

1. Write down what the review is against: engine and exact version, row counts and table and index sizes for every table touched, whether the migration runs in one transaction, any lock or statement timeout, and the replication topology. A migration that took seconds on a small copy says nothing about a table with a hundred million rows, so confirm the size of the table you are actually changing.
2. Classify every statement by the lock it takes and whether it rewrites the table, using the documentation for that exact engine version. Record the duration class: metadata-only, full scan under a lock that blocks writes, or full table rewrite. Treat any statement whose lock or rewrite behavior you have not confirmed for this version as unknown, not as safe.
3. Check the dangerous patterns for the engine in front of you. On PostgreSQL, examples to verify rather than assume: adding a column with a volatile default, changing a column type, setting NOT NULL by scanning the table instead of validating a NOT VALID constraint, building an index without CONCURRENTLY, adding a foreign key that validates existing rows, and VACUUM FULL or CLUSTER. On MySQL, examples: a DDL algorithm that falls back to COPY, a change that cannot use LOCK=NONE, and the metadata lock taken at the start and end of an online DDL. For any long operation, decide whether it waits for a lock and what queues behind it.
4. Check the order against the application deploy. Old code runs against the new schema during the rollout, and new code runs against the old schema during a rollback. Name the pattern: expand then contract, dual write, or a hard cutover with downtime. Flag any rename, drop, type change or new NOT NULL column without a default that the code currently deployed would break.
5. Check the backfill separately from the DDL. State the batch size, the key the batches walk, whether each batch is idempotent and resumable, whether it competes with production traffic, and how progress is observed. Do not run an unbounded update over the whole table inside the migration transaction.
6. Check reversibility and the verification plan. A down migration that loses data is not a rollback, so say what the real recovery is: restore, backfill forward, or a compensating change. Name the queries that confirm the change worked, and the ones that confirm the old code still works.
7. Return `statement | engine behavior for this version | duration class and lock | what blocks | deploy-order risk | reversibility | required change or evidence`. Label each finding `confirmed`, `possible` or `not checked`. Do not run the migration against production to find out.

## Worked checks

- A migration adds a nullable column, backfills in batches by primary key, then adds an index. The column addition is metadata-only, but a non-concurrent index build on a busy table blocks writes for the whole build. Report the index as its own finding and require the concurrent form where the engine supports it, with its own failure mode: an interrupted concurrent build can leave an invalid index that has to be dropped and rebuilt.
- A migration sets NOT NULL on a large existing column. The scan holds a lock that blocks writes for its duration. A check constraint added as NOT VALID and then validated takes a weaker lock; that is a different migration and has to be deployed before the NOT NULL change.
- A migration renames a column. The rename itself is metadata-only, so the migration looks cheap, yet the deployed code still writes the old name and fails. Report that as a deploy-order finding, not a lock finding.
- A down migration drops the column that the up migration added after a backfill wrote data into it. The down path succeeds and destroys the backfilled data, so it is not a rollback. Name the restore or the forward fix as the real recovery.
