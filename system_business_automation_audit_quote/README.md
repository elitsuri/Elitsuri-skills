# System Business Automation Audit & Quote

Turns a messy business-process description into a scored automation audit, a conservative ROI range, and a tiered Hebrew proposal (diagnosis → pilot → expansion + maintenance).

## Why
Owners don't buy "automation"; they buy time back and fewer dropped customers. Without a baseline, any ROI looks invented — so this skill collects frequency, minutes, errors and existing systems first, scores each opportunity reproducibly, and is willing to say "not worth it".

## Layout
- `SKILL.md` — the playbook the agent follows
- `scripts/audit_scorer.py` — deterministic scoring/ROI calculator (JSON in, JSON out)
- `templates/` — Hebrew diagnosis questions and proposal skeleton
- `examples/` — a worked, fictional example
- `tests/` — unit tests for the scorer
- `docs/protocol.md` — decision bands and guardrails
- `README.he.md` — Hebrew explanation

## Run
```bash
python3 scripts/audit_scorer.py examples/audit.example.json
python3 -m unittest discover -s tests
```
