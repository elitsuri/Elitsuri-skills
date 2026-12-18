# Hebrew Reel Hook Lab

Turn one real business or student pain into testable Hebrew Reel hooks,
a 20-35 second script and one lead CTA — scored before publishing and
measured by qualified leads per 1,000 views, not likes.

- `SKILL.md` — the skill definition an agent loads.
- `scripts/hook_lab.py` — local scorer/validator and honest A/B judge:
  banned promises and exact duplicates block; small samples return
  "inconclusive" instead of a fake winner.
- `docs/hook-formulas.he.md` — Hebrew hook formulas by track.
- `docs/protocol.md` — pain → hook batch → script → publish → learn.
- `templates/` — Hebrew brief, script and A/B log templates.
- `examples/hooks.example.json` — fictional example batch.
- `tests/` — unit tests for scoring, blocking and A/B verdicts.

Run: `python3 scripts/hook_lab.py score examples/hooks.example.json`
and `python3 scripts/hook_lab.py ab examples/hooks.example.json`.

Anonymous System Business only; students get tutoring and guided
practice only; no invented results. MIT license, see `LICENSE`.
Hebrew explanation: `README.he.md`.
