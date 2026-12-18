# System Business Discovery Call Coach

A full skill project for the 20-minute discovery call between a lead's
reply and a quote: a scored pre-call brief, a Hebrew call script built on
the 40%-talk rule, an objection bank that answers without pressure, an
honest qualification scorer with a real polite-no path, and a post-call
review that refuses to call a lecture a discovery.

## Layout

- `SKILL.md` — the operating protocol the agent follows.
- `docs/protocol.md` — scoring model, verdicts and boundaries in detail.
- `templates/` — Hebrew pre-call brief, call script, objection bank and
  post-call summary.
- `scripts/call_coach.py` — stdlib-only scorer:
  `brief | qualify | review <file.json>`.
- `examples/*.example.json` — fictional example inputs for all three commands.
- `tests/test_call_coach.py` — unit tests (17 cases).

## Run

```bash
python3 scripts/call_coach.py brief examples/brief.example.json
python3 -m unittest discover -s tests -v
```

No network, no recording, no personal data: inputs are the owner's own
notes about business facts, and every example here is fictional.
