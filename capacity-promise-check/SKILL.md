---
name: capacity-promise-check
description: Check whether a delivery promise fits a team calendar and known dependencies. Account for role-specific and shared capacity, existing work, estimate ranges and approvals. Produce an internal feasibility verdict, not a commitment.
---

# Capacity Promise Check

A due date is feasible only if the right people can do the right work in order before the deadline. Separate fit on paper from a promise to a client.

1. Fix the requested deliverable, definition of done, deadline/timezone and who can approve schedule risk. Break work into estimate ranges per stage, include review/rework and external wait, and state dependencies. Partition true alternatives instead of assuming that optional work fits.
2. Map weekly or daily capacity by person or independently staffed role. Subtract confirmed commitments, leave, usual support and a stated reserve once, from the proper bucket. Do not count one person twice under two roles. Mark unknown time or unverified upstream timing rather than filling it from a typical week.
3. Check both capacity and ordering. Place prerequisite stages first; a later reviewer with nominal availability does not help if the work arrives afterward. Check concurrency limits and protected windows. Compare base and high estimates. Keep contingencies separate from work that is already known.
4. Use `fits high estimate`, `fits base only`, `does not fit base` or `unverified`. Do not make a firm promise based on `fits base only` without explicit risk acceptance. If over, show the first bottleneck and what could change it: cut scope, move the deadline or confirm extra capacity. If numeric headroom exists but ordering fails, report the ordering bottleneck instead.
5. Provide the earliest plausible window only if dependencies support it. Record the remaining check, owner and approval. Do not change calendars or send commitments.

Output: `Deadline and timezone | scope | capacity by bucket | base/high load | critical dependencies | verdict | smallest change that could work`.

## Optional local bucket checker

Use `python3 scripts/check_capacity.py examples/capacity.json` with Python 3.9+. This checks only hours within explicitly planned role/person-period buckets, not calendars. Supply **integer minutes**; provide confirmed total, already booked and reserve for each unique time/staffing bucket. Allocation rows describe where scoped work is proposed, not where the checker will place it. Mark `ordering_verified` and `exclusive_buckets_verified` only after checking, including person overlap across roles, approval waits and actual deadline. Set either flag false if unverified or violated. A numeric base shortfall is reported regardless of those flags; the checker never treats bucket fit as a deadline promise.
Run `python3 -m unittest discover -s tests` from this skill folder. Exit 0 means a report was produced, even if the verdict does not support the deadline; exit 2 means invalid input or an unreadable file.

See [worked checks](examples/scenarios.md) for review bottlenecks and dependency timing.
