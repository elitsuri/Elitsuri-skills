# System Business Demo Builder

Turn one verified prospect pain into a labeled, fake-data sales demo inside a
fixed timebox — readiness gate, three-minute walkthrough, expiry and cleanup.

- One workflow, 3–7 steps, warm leads only.
- Fake data only; never real client data or credentials.
- Every screen labeled "illustrative demo — fictional data".
- No promised savings or results; show what the flow does.
- `scripts/demo_planner.py` validates the spec (fail-closed), scores
  readiness (≥80 and zero blockers to send) and tracks expiry/cleanup.
- Hebrew explanation: `README.he.md`. Protocol: `docs/protocol.md`.
- Tests: `python3 -m unittest discover -s tests -v`

MIT. See `LICENSE`.
