# Acceptance drills (run before go-live and after receiver changes)

Use a test source name and synthetic payloads. Each drill passes only
with the exact decision and exit code shown; record outputs as evidence.

| # | Drill | Expected |
| --- | --- | --- |
| 1 | Deliver a new signed event | `SIGNATURE_OK`, then `CLAIMED` (0); side effect happens once |
| 2 | Redeliver the identical event after completion | `DUPLICATE_DONE` (2); side effect does not repeat |
| 3 | Redeliver while the first is still processing | `IN_PROGRESS` (2); no second effect |
| 4 | Same key, changed amount | `CONFLICT` (3); alert fires; nothing processed |
| 5 | Tamper one byte of the body, keep the signature | `SIGNATURE_REJECTED` (3) |
| 6 | Replay a valid signed delivery with an old timestamp | `SIGNATURE_REJECTED` (3), replay reason |
| 7 | Kill the worker mid-processing; wait past the lease; redeliver | `RETRY_CLAIMED` (0) with generation + 1 |
| 8 | The killed worker wakes and tries to complete | Rejected: fenced out (exit 1) |
| 9 | Force downstream failure repeatedly | `FAILED_RETRY_SCHEDULED` with growing backoff, then `DEAD` (3) at max attempts |
| 10 | Redeliver a dead event | `DEAD` (3); no automatic reprocess |
| 11 | Corrupt a copy of the ledger and claim against it | `ERROR` (1); file byte-identical afterwards |
| 12 | Inspect the ledger after all drills | No payloads, no raw keys, no emails, no secrets anywhere in the file |
| 13 | Run `report` | Duplicates/conflicts/dead counts match the drills, with denominators |
| 14 | Deliver seq=2 for an entity, then seq=1 with a new key | `STALE_SEQUENCE` (2); older event never applied |
| 15 | Claim against a mistyped ledger path | `ERROR` (1); no new ledger silently created |
| 16 | Put an email or secret-shaped string in `--event-type` / `--error` | Rejected, or redacted in the ledger; inspect the file |

Drills 2, 4, 5, and 8 are the ones that catch real money bugs. If time
forces a subset, run those four plus drill 1.
