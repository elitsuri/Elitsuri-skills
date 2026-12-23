---
name: pagination-export-check
description: Review an offline page manifest for missing links, repeated pages, duplicate record IDs and totals that do not match the same snapshot and filters. Use to check collection coverage, not row schemas, live APIs or row contents.
---

# Pagination Export Check

1. Define the intended collection, filters, stable record identity, first-request marker and documented terminal signal. Record how the source provides a stable view: a snapshot token, an export run ID with immutable results, or equivalent evidence. A local run label is not evidence of a stable source view.
2. Collect one manifest line per request/response pair. Record the requested page marker, returned next marker and record IDs in observed order. Use local aliases for opaque markers and IDs; preserve equality under aliasing. Never put credentials, complete request URLs, raw cursor tokens or customer data in the manifest. Follow the documented terminal signal: a short or empty page can still point to a next page.
3. Walk from the first request through every next marker. Flag repeated request markers, references to an absent page, pages outside the chain, missing terminal and repeated record IDs. Use the intended record identity, not a caption, row number or mutable label. If repeated IDs are valid by contract, choose the full identity (for example, `order-id + line-id`) or use another check.
4. Compare the unique ID count with a source total **only** if the total covers the exact filters, record identity and snapshot. A matching count cannot repair a broken chain or prove membership. A complete chain without a verified stable view and comparable total is `unverified`; report what passed and what is missing. If independent expected IDs exist, compare both sets and report missing and extra counts separately.
5. Report `failed checks`, `unverified`, or `passed supplied checks`. Include the first defect and the next source check. Keep IDs and page tokens out of shared reports. Do not fetch pages, retry jobs or modify data as part of this review.

Output: `Collection and filters | stable-view evidence | chain and terminal | pages visited/supplied | unique/expected records | findings | next check`.

## Optional offline checker

From the skill directory, run `python3 scripts/check_pages.py examples/complete.json` with Python 3.9+. The checker uses a deliberately small manifest: `pages` contains objects with `request`, `next`, and `ids`. `null` is allowed for the initial request and terminal next marker only; aliases are nonempty strings. `stable_snapshot_verified` attests to one stable source view across all supplied pages; `comparable_total_verified` attests that `expected_total` is a source count for that same view, filters and identity. Leave these false if unsupported and set an unknown total to `null`. The checker cannot verify either attestation or check individual payloads or independent membership. It emits counts and finding codes only. Exit `0` means supplied checks passed, `1` means failed or unverified, and `2` means unreadable or invalid input.

See [review cases](examples/scenarios.md). Run `python3 -m unittest discover -s tests` for the checker tests.
