# System Business Lead Follow-up

A professional skill project for handling outreach replies and silent leads with verified facts, timed follow-ups and a hard stop. Two tracks: business clients and student tutoring.

## What it does

- Verifies every claim against the live profile before writing.
- Turns a positive reply into a free four-question diagnosis, then a deep diagnosis credited toward setup.
- Follows up with silent leads on a fixed schedule and stops completely after refusal or silence.
- Keeps a dated ledger so no lead gets a duplicate or early message.

## Structure

- `SKILL.md` — the skill definition loaded by the agent.
- `skill.yaml` — skill metadata.
- `templates/` — message templates for both tracks.
- `scripts/lead_tracker.py` — ledger tool: add leads, record events, list due follow-ups.
- `tests/test_lead_tracker.py` — unit tests for the tracker rules.
- `docs/protocol.md` — the full follow-up protocol.
- `examples/ledger.example.json` — example ledger with fictional leads.

## Quick start

```bash
python3 scripts/lead_tracker.py --ledger examples/ledger.example.json due
python3 -m pytest tests/ -q
```

## Rules in short

Business: at most three follow-ups, at 48 hours, then +4 days, then +7 days.
Student: at most one follow-up, after 3 days.
Refusal or silence after the last follow-up means a complete stop. No mass messaging, no invented results, demos always labeled as examples.

## License

MIT. See `LICENSE`.
