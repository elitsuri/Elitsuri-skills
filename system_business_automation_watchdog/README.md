# System Business Automation Watchdog

Watches live client automations (Make/n8n/API) after go-live: detects
silent failures (no runs, no errors, leads quietly falling), triages
P1–P4, alerts the client in plain Hebrew, and reports monthly value
with honest denominators. Monitor-and-alert by default — it never
auto-retries irreversible or paid actions, never calls missing data
"healthy", and redacts secret-looking values from its output.

## Use
```bash
python3 scripts/watchdog.py check examples/snapshot.example.json
python3 scripts/watchdog.py report examples/monthly.example.json
python3 -m unittest discover -s tests -v
```

## Layout
- `SKILL.md` — the skill definition the agent loads.
- `scripts/watchdog.py` — health scoring, severity triage, monthly report.
- `docs/protocol.md` — check cadence, incident log, escalation, verification.
- `templates/` — Hebrew client alerts, live-automation registry, monthly report.
- `examples/` — fictional snapshots. `tests/` — unit tests.

MIT. See `LICENSE`. Hebrew explanation: `README.he.md`.
