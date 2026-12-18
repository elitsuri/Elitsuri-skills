# System Business Client Delivery

Deliver a sold automation project end to end: frozen scope, secure
access without passwords, visible milestones, QA and UAT gates before
go-live, handover, training and a defined support window.

The audit skill prices the work and lead follow-up wins the reply;
this skill is the missing link that delivers what was sold — without
scope creep, leaked credentials, double-sends, or a go-live nobody
approved.

## Layout
- `SKILL.md` — the skill definition the agent loads.
- `scripts/delivery_tracker.py` — validates a project file, reports
  progress/overdue/blocked, and enforces go-live gates
  (`status` / `gate` / `validate`; gate exits 2 while not ready).
  A secret stored in the project file is an error.
- `docs/protocol.md` — the eight-stage delivery protocol.
- `templates/` — Hebrew client templates: scope approval, access
  request, UAT sign-off, handover.
- `examples/project.example.json` — fictional example project.
- `tests/` — unit tests for the tracker and its gates.

## Quick start
```bash
python3 scripts/delivery_tracker.py status examples/project.example.json --today 2026-01-15
python3 scripts/delivery_tracker.py gate examples/project.example.json   # exits 2: not ready
python3 -m unittest discover -s tests
```

MIT. See `LICENSE`. Hebrew explanation: `README.he.md`.
