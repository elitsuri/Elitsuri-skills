# CSV import runbook: <feed name>

Contract: <schema file + fingerprint>  Producer: <who sends it>
Schedule: <when>  Loader: <job/system that consumes it>

## Before load
- [ ] `validate` decision is PASS (or warnings accepted in writing by <name>)
- [ ] Row count is in the expected range for this feed: <range>
- [ ] Fingerprint matches the agreed contract version

## On FAIL
1. Do not load, do not hand-edit the file into passing.
2. Send the masked error report to the producer; it names rows/rules
   without exposing values.
3. If the producer intentionally changed shape: update the schema,
   run `diff`, and treat BREAKING as a migration, not a fix.

## After load
- [ ] Record file name, row count, schema fingerprint, decision
- [ ] Spot-check totals against the producer's control totals
