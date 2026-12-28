---
name: backup-restore-drill-check
description: Plan and evidence a restore drill for a system's backups before a real loss. Check what the backup actually contains, the recovery point and recovery time it can meet, and how the restored copy is verified.
---

# Backup Restore Drill Check

Use before claiming a system is recoverable, after a backup or retention change, and when a recovery time or recovery point has to be promised to someone. This checks whether a restore has been proven. It does not design a backup system and does not run one against production.

1. Name what has to be recovered, not what is backed up: the database, the object store, the configuration, the secrets, the queue state, the DNS records and the code version that goes with the data. A backup that holds data but not the schema version, the encryption key or the configuration restores into something that cannot start.
2. Record the two numbers you are testing against, with their source: the recovery point objective (how much data may be lost) and the recovery time objective (how long recovery may take). If nobody stated them, write down the numbers the current setup implies, because a 24-hour backup interval means up to 24 hours of data loss whether or not anyone agreed to it.
3. Read the backup job's real coverage before trusting its label: which tables or buckets, whether it is a physical or logical copy, whether it is incremental and what it depends on, where the copy lives, whether it is encrypted and who holds the key, and whether it has ever been restored. A snapshot with no restore test is an assumption, not a recovery path.
4. Choose the drill target: an isolated account, project or host with the same engine version and no route to production credentials. Restoring over the live system, or into a host production can reach, turns a drill into an incident. State the isolation explicitly.
5. Restore, and time it. Record wall-clock start and end, who did it, and where the time went: retrieval, decompression, replay, index rebuild, application start, verification. Compare the total with the recovery time objective, and note that a drill without the pressure of an outage is a lower bound.
6. Verify the restored copy with queries that would fail if the data were truncated, stale or missing a table: row counts against the source at the same point in time, the newest record and its timestamp, referential checks, and one application-level read that uses the data the way the product does. Record the point in time the copy represents, so the achieved recovery point can be compared with the objective.
7. Check the parts that are usually missing: encryption keys available outside the backed-up system, the restore procedure written down and followed by someone who did not write it, credentials and configuration for the restored copy, retention long enough to survive a slow discovery, and an off-site or separate-account copy where the objective needs one.
8. Return `component | what the backup contains | drill result and timing | achieved recovery point | gap against the objective | fix and next drill date`. Label each finding `confirmed`, `possible` or `not checked`. Do not report a system as recoverable on the strength of a backup job that succeeded.

## Worked checks

- The database is backed up nightly and the restore drill takes 40 minutes, while the recovery time objective is 30. The backup is not the problem; the objective is missed by 10 minutes, and the report has to say so with the components that consumed the time.
- A restore completes and the application will not start because the configuration and the encryption key lived only in the lost environment. Report the drill as failed on completeness, not on data: a full copy of the data is not a recovery.
- The backup interval is 24 hours and no transaction log is archived. The implied recovery point is up to 24 hours of lost writes, so a promise of "no data loss" is unsupported. Report the implied objective and what archiving would change.
- A restore is tested by copying the backup over the staging database the team also uses for demos. The restore succeeds, the staging data is gone, and the drill proved nothing about isolation. Report the target choice as the finding.
