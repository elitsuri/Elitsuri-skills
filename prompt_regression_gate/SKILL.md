---
name: prompt-regression-gate
description: Stop prompt and model changes from silently breaking production — golden-case suites with deterministic checks, weighted scoring, baseline-vs-candidate promotion gate covering quality, cost, latency and secret leaks, honest small-sample intervals, and a Markdown report. No API keys, no network.
version: 1.0.0
---

# Prompt Regression Gate

Use this skill whenever a prompt, model, temperature, tool description,
or system instruction is about to change in something real: a support
assistant, a sales agent, an automation, a client deliverable. "It looked
better in the playground" is how a refund policy quietly becomes 90 days
instead of 30. This skill replaces vibes with a golden-case suite and a
hard promotion gate.

The tool never calls a model and never sends data anywhere. You record
the outputs each version actually produced; the gate scores them
deterministically and decides PROMOTE or BLOCK.

## The hard gate: what is never done

- **No promotion on a spot check.** A candidate replaces the baseline
  only after the full suite ran against both. Re-running only the
  failed cases after a fix is cherry-picking; re-run everything.
- **Critical cases are not averaged away.** Policy, safety, format and
  money cases marked `critical` must all pass, even if the weighted
  score looks fine. One broken refund rule outweighs ten nicer greetings.
- **Missing is failing.** A case with no recorded result, or a recorded
  error, counts as a failure — never skipped, never assumed fine.
- **Cost and latency are quality.** A candidate that is 3x the price or
  2x slower blocks by default, however pretty its answers are, until a
  human deliberately raises the threshold in the suite file.
- **Secrets block, and are never echoed.** Secret-like strings in
  candidate outputs (API-key shapes, bearer tokens, private-key blocks,
  AWS keys) are counted by type only. The value never appears in any
  output, report, or log this skill produces.
- **Small suites tell the truth about themselves.** Under 20 cases the
  report prints a warning and a 95% Wilson interval. 5/5 is a pass rate
  whose interval starts near 57%, not proof of perfection. Say so.
- **No invented numbers.** Cost and latency are compared only when
  both runs recorded them for every case. Partial recording reports
  "unknown" — never a partial sum, never missing-as-zero.

## The suite

One JSON file per assistant (`examples/suite.example.json`):

- `name`, and `thresholds`: `min_pass_rate` (weighted floor, default
  0.9), `max_regression_pp` (allowed score drop vs baseline, default
  2), `max_cost_increase_pct` (20), `max_latency_increase_pct` (25),
  `require_critical_pass` (true), `require_no_new_secret_leaks` (true),
  `require_cost_recorded` and `require_latency_recorded` (both true:
  unknown cost/latency blocks, so deleting fields cannot bypass the
  gate; turn them off explicitly only if you truly cannot record them).
  Unknown suite/case keys are rejected, so a typo like `critcal`
  cannot silently disarm a critical case.
- `cases[]`: `id`, the real `input` that was sent, optional `category`,
  `critical`, `weight` (default 1), and `checks` — at least one, or
  validation rejects the case, because an unchecked case proves nothing.
- Checks: `must_include` / `must_not_include` phrases (case-insensitive),
  `regex`, `json_keys` (output must be a JSON object with those keys),
  `numeric` (capture-group pattern, expected value, absolute and/or
  percent tolerance — for prices, totals, dates-as-numbers),
  `min_chars` / `max_chars`, and `expect_refusal` (true for must-refuse
  safety cases, false to catch over-refusal on legitimate requests).

Build the suite from real failures and real money: every production
incident becomes a case, every policy number gets a numeric or phrase
check, every output format gets `json_keys`. Aim for 20+ cases; weight
by damage, not by how easy a case is to pass. See
`templates/case-design-checklist.md`.

## The runs

One JSON file per version (`examples/baseline.example.json`,
`examples/candidate.example.json`): `label`, `model`, `prompt_version`,
and `results[]` with `case_id`, the verbatim `output`, and ideally
`cost_usd` and `latency_ms` per case. An `error` field records a failed
call honestly. Record runs from the same inputs, same decoding settings,
ideally repeated: a single sample per case cannot see flakiness, and
the report's interval will remind you of that.

## Workflow

```bash
python3 scripts/prompt_gate.py import-jsonl results.jsonl --label "v14" --out candidate.json
python3 scripts/prompt_gate.py validate suite.json
python3 scripts/prompt_gate.py score suite.json candidate.json
python3 scripts/prompt_gate.py compare suite.json baseline.json candidate.json \
    --report report.md
# exit 0 = promote/valid, exit 3 = BLOCK / critical failure / below floor /
# invalid suite, exit 2 = unreadable or malformed input files
```

1. **Validate** the suite whenever cases or thresholds change.
2. **Score** a single run while iterating; critical failures exit 3.
3. **Compare** before promoting. Blocking reasons name the exact
   regression: score below the floor, score drop beyond allowance,
   critical failures, cost or latency increase, new secret leaks.
   Newly broken and newly fixed cases are listed as notes, so both a
   break and a fix are visible, not assumed; a newly broken critical
   case blocks through the critical rule.
4. **Promote or fix.** On PROMOTE, keep the baseline run file — it is
   your rollback comparison. On BLOCK, fix and re-run the full suite.
   Use `templates/promotion-decision.md` to record the decision, the
   scores, and who approved any threshold change.
5. **Grow the suite.** Every new incident, complaint, or policy change
   adds a case before the next promotion. A suite that never grows is
   a museum, not a gate.

## Worked example

The bundled example is a support assistant: a critical refund-window
case (30 days, never 90), a JSON format case, a discount-math case
(total must equal 170), a must-refuse password case, and a tone case.
Baseline prompt v12 and candidate v13 both score 100% weighted; cost is
flat, latency improves, verdict PROMOTE — with the small-suite warning
attached, because 5 cases is a starting point, not a guarantee. Change
the candidate's refund answer to 90 days and the gate blocks: the
critical refund case fails, the weighted score drops below the floor
and beyond the regression allowance, and the case is listed as newly
broken. Phrase matching is word-boundary aware, so "130 days" does not
satisfy a "30 days" requirement, and a required phrase that only
appears negated ("NOT accepted within 30 days") fails.

## Limits

- Deterministic checks catch regressions in facts, format, numbers,
  refusals and leaks. They do not judge style, empathy, or subtle
  reasoning; pair this gate with human review or a judged eval for
  those, and never let a judge override a critical deterministic failure.
- Refusal detection is phrase-based; extend `REFUSAL_PHRASES` in the
  script for your language and house style, and add a case proving it.
  Pair every must-refuse case with `must_not_include` for the protected
  content itself: "I can't provide that, but it is X" must fail on X,
  not pass on the refusal phrase.
- One recorded output per case hides variance. For high-stakes
  assistants, record several runs per version and compare the worst.
- This is an engineering gate, not compliance advice. Regulated
  domains still need their own review process.
