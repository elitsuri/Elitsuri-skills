# Incident runbook

First moves for every incident: note the entry id, source, and decision;
do not edit the ledger by hand; do not delete entries to "unblock" a
delivery. The ledger is evidence.

## CONFLICT (same key, different payload)

Meaning: a key was reused with different content. Causes: provider bug,
key derived from something non-unique (a date, a customer id), or an
attacker probing. Actions:

1. Identify the original event in the provider dashboard by time and
   source; confirm what was actually processed.
2. Check how the key is derived. If it is not unique per intended
   effect, fix the derivation before resuming; existing entries stay.
3. Never force-process the conflicting delivery. If the second payload
   is legitimate business, it needs a new key from the source system.

## DEAD entries accumulating

1. Run `export-dead` and group by `last_error`.
2. Fix the downstream cause first (credentials, quota, schema change).
3. Replay from the provider dashboard so a fresh delivery goes through
   verify + claim. A dead entry answers `DEAD` to the same key until a
   human runs `requeue-dead --yes --reason "<what changed>"`, which is
   recorded in the entry (`requeue_count`, `requeue_reason`). Requeue
   only after the downstream cause is fixed; then replay from the
   provider dashboard so the delivery claims the requeued entry.

## Duplicate spike (duplicate_hits jumps)

Usually a provider retry storm or a receiver that stopped acking.
Check ack latency and 5xx rates first; duplicates are the guard working
as designed. Quote the rate with its denominator (duplicates of total
deliveries) before calling it an incident.

## Signature failures spike

Check secret rotation on the provider side, clock skew on the receiver,
and whether a platform change started re-serializing the body before
verification. Do not widen tolerance or disable verification to make
the spike stop; that converts an availability problem into a forgery
window.

## Expired leases in report

Workers are dying mid-processing or the lease is shorter than real
processing time. Run `sweep`, then measure processing duration and
resize `--lease-seconds`. Repeated expiries on one source usually mean
a hanging downstream call without a timeout.

## Ledger corrupt / gate ERROR

The gate fails closed and leaves the file untouched. Restore the ledger
from backup to a new path, point the receiver at it, and keep the
corrupt file for forensics. While the gate is down, deliveries get 500
and providers retry; that is safer than processing unguarded.
