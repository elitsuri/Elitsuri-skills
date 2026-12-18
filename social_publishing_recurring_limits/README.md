# Recurring Social Publishing Limits

A professional skill project for keeping recurring or high-frequency
social publishing inside one shared daily account budget, with a
cross-job stop after a daily limit or disconnection. Born from repeated
HTTP 429 daily-limit blocks on a new business Instagram account whose
hourly post job and 3-hourly video job each assumed the full allowance.

## What it does

- Budgets the account, not each job: posts, reels, stories and manual
  publishing all draw from one daily budget in one ledger.
- Gates every publish attempt with a `check` that blocks on an unknown
  account, an in-force stop, or a used-up budget.
- Stops all jobs for the rest of the day after a 429/daily limit, keeps
  the blocked item at the front of tomorrow's queue, and reports to the
  owner once instead of once per failed run.
- Treats disconnection the same way, clearing only after a verified
  reconnect of the exact account.

## Structure

- `SKILL.md` — the skill definition loaded by the agent.
- `skill.yaml` — skill metadata (amends the base social publishing skill).
- `scripts/publish_ledger.py` — ledger tool: init-account, check,
  record-published, queue-add/remove, record-action (follows),
  record-stop, clear-stop, mark-reported, set-budget, status.
  Ledger access is file-locked and writes are atomic.
- `tests/test_publish_ledger.py` — unit tests for the budget/stop rules.
- `docs/protocol.md` — the full protocol and the incident behind it.
- `templates/` — Hebrew job-body guard, limit report, realistic-pace note.
- `examples/ledger.example.json` — example ledger with a fictional account.

## Quick start

```bash
python3 scripts/publish_ledger.py --ledger examples/ledger.example.json \
  check --account @example-business --date 2026-12-18   # BLOCK stop_limit
python3 scripts/publish_ledger.py --ledger examples/ledger.example.json \
  check --account @example-business --date 2026-12-19   # ALLOW, reel first
python3 -m unittest discover -s tests
```

## Rules in short

One account, one budget, one queue, one ledger every run checks first.
A limit or disconnection stops every job for that account that day.
Waiting prepared items publish first tomorrow, after a duplicate check.
Say the realistic pace once; never retry into a cap.

## License

MIT. See `LICENSE`.
