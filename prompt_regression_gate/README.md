# Prompt Regression Gate

Stop prompt and model changes from silently breaking production.
Golden-case suites with deterministic checks, weighted scoring, and a
baseline-vs-candidate promotion gate covering quality, cost, latency
and secret leaks — with honest small-sample intervals instead of
false confidence. Standard-library Python, no API keys, no network.

## Quick start

```bash
python3 scripts/prompt_gate.py validate examples/suite.example.json
python3 scripts/prompt_gate.py score examples/suite.example.json \
    examples/candidate.example.json
python3 scripts/prompt_gate.py compare examples/suite.example.json \
    examples/baseline.example.json examples/candidate.example.json \
    --report report.md
python3 -m unittest discover -s tests -v
```

Exit codes: `0` promote / valid, `3` blocked / critical failure /
below the score floor / invalid suite, `2` unreadable or malformed
input files. `import-jsonl` converts a JSONL results export from an
eval runner or gateway into a run file. Wire `compare` into CI to gate prompt changes
exactly like code changes.

## What is inside

- `SKILL.md` — the protocol: hard gate, suite design, workflow, limits.
- `scripts/prompt_gate.py` — validator, scorer, comparison gate,
  Markdown report, secret-leak detection that never echoes values.
- `examples/` — a support-assistant suite with baseline and candidate
  runs that promote; break the refund answer to see it block.
- `templates/` — case-design checklist, promotion-decision record,
  and a GitHub Actions workflow that blocks merges on BLOCK.
- `docs/protocol.md` — operating rhythm, thresholds guidance, rollout.
- `tests/` — 43 unit tests covering validation, scoring, comparison,
  leak handling, and CLI exit codes.
