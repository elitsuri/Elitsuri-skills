# Pagination review cases

All collections, IDs and pages below are fictional.

## P1. An empty page is not the end

In [complete.json](complete.json), a catalog export has three records in a verified snapshot. The empty second page still points to the last page. Expected: three pages visited, three distinct records, and `passed supplied checks`.

## P2. Right count, incomplete chain

The first page points to `p-b` and contains `item-1`. A supplied page requested `p-c` and contains `item-2`. Expected total: two. Expected: `failed checks`; `p-b` is missing and `p-c` is not reachable. The equality between the supplied unique count and the expected count cannot override either finding.

## P3. Good chain, unstable view

A live listing sorted by title exposes no stable view. Pages link cleanly and show 30 unique IDs. The UI shows 30 items, but this is a live count. Expected: `unverified`. Thirty is the observed count, not proof that the same 30 items were collected.

## P4. Count ignores one missing and one extra ID

A stable, complete source manifest independently confirms `sample-01`, `sample-02`, `sample-03`; the collected IDs are `sample-01`, `sample-02`, `sample-04`. Expected in the manual review: one missing and one extra ID. This goes beyond what the optional chain-and-count checker can detect.
