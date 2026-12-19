# Operating protocol

## Rhythm

- Every prompt, model, or decoding change: full suite, baseline vs
  candidate, decision recorded. No exceptions for "tiny" wording tweaks;
  tiny tweaks are the ones that flip a policy number.
- Weekly: review production failures and complaints; each becomes a
  case or an explicit "not a regression risk" note.
- Monthly: prune cases that test retired policy, re-check weights
  against current damage, and confirm thresholds still match budget.

## Choosing thresholds

- `min_pass_rate`: the floor below which the assistant should not serve
  users at all. Start at 0.9 weighted; raise it as the suite grows.
- `max_regression_pp`: how much weighted score a change may trade for
  other wins. 2 points is a sane default; 0 is right for regulated or
  money-moving assistants.
- `max_cost_increase_pct` / `max_latency_increase_pct`: tie these to
  the unit economics of the product, not to taste. If a quality win is
  worth 50% more cost, raise the threshold deliberately and record who
  approved it in the promotion-decision template.
- Never loosen a threshold in the same change that needs the loosening
  to pass, without a second person reviewing. That is moving the goal
  posts during the kick.

## Recording runs faithfully

- Same inputs, same decoding settings, same tool availability for
  baseline and candidate; note any difference in the run label.
- Record `cost_usd` and `latency_ms` per case from the provider
  response or your gateway logs. Missing values block by default
  (require_cost_recorded / require_latency_recorded); they are never
  treated as zero or as a partial sum.
- For flaky or high-stakes assistants, record 3 runs per version and
  gate on the worst candidate run, not the best.
- Keep run files. They are the audit trail for "when did this break?"
  and the rollback comparison when production disagrees with the gate.

## Rollout after PROMOTE

1. Ship to a small slice first when the platform allows it.
2. Watch the critical-case topics in production (policy numbers,
   refusals, formats) for the first day.
3. If production contradicts the gate, add the failing input as a
   case before fixing the prompt. The suite learns first, then the
   prompt changes, then the gate re-runs.

## Anti-patterns

- Editing checks to match the candidate's wrong answer.
- Deleting a failing case instead of fixing the prompt or the policy.
- Comparing a candidate run on easy inputs against a baseline run on
  the full suite.
- Reporting "100% pass" from a 5-case suite without the interval.
- Treating a judged/style eval as a substitute for deterministic
  checks on numbers, formats, and refusals.
