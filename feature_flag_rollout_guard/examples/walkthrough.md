# Walkthrough

All commands use `--as-of 2026-12-19` so the results below are
reproducible regardless of when you run them.

## 1. A healthy inventory passes

```bash
python3 scripts/feature_flag_guard.py check examples/inventory-healthy.json --as-of 2026-12-19
# PASS as of 2026-12-19: 6 flags (5 active, 0 retiring, 1 retired),
# 0 breaking, 0 warnings, stale/expired 0/5 of live flags   (exit 0)
```

Note what "healthy" required: the critical checkout flag has an owner,
an expiry, a tested kill switch, a 5-minute rollback, and test
coverage; the experiment has an end date and its own exclusive group;
the permission flag fails closed (`default_value: false`).

## 2. An at-risk inventory fails with named findings

```bash
python3 scripts/feature_flag_guard.py check examples/inventory-at-risk.json --as-of 2026-12-19
# FAIL ... 13 breaking, 4 warnings, stale/expired 1/5 of live flags (exit 3)
```

The story in the findings: `old_search_ranking` expired in June, sits
at 100% with no owner and no kill switch, and jumped 20% -> 100%.
`admin_impersonation` fails open and its review is overdue.
`payments_kill` was never tested. Two pricing experiments serve the
same `new-users` segment inside one exclusive group.

## 3. The plan says what to do first

```bash
python3 scripts/feature_flag_guard.py plan examples/inventory-at-risk.json --as-of 2026-12-19
```

Breaking flags come first, ordered by deadline, each with its finding
codes and a concrete next action (delete the flag and dead branch,
set `default_value=false`, test the kill switch, segment the
experiments). `plan` returns exit 3 here, so it can gate a pipeline
on its own.

## 4. Pin the inventory in CI

```bash
python3 scripts/feature_flag_guard.py fingerprint inventory.json
```

Store the hash next to the inventory. Any silent policy weakening or
inventory edit changes it, and `policy-weakened` warnings explain the
policy part in plain language.

## Adopting it on a real flag system

1. Export flags from your vendor (or maintain the JSON by hand for a
   small system) into the schema in `docs/protocol.md`.
2. Run `check` weekly and in CI on inventory changes. Expect the
   first run to FAIL — that list is your cleanup backlog, ordered by
   `plan`.
3. Fix breaking findings first: assign owners, set expiries, test
   kill switches, delete 100%-rollout flags.
4. Only then consider `--fail-on-warning` for strict CI.
