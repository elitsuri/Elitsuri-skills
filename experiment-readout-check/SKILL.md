---
name: experiment-readout-check
description: Review a small A/B test or operational pilot before calling a winner. Check assignment, measurement, uncertainty, practical impact and guardrails. Use for an experiment result, not a general dashboard metric review.
---

# Experiment Readout Check

Separate the estimate from the decision. Do not promote a pilot to a causal experiment or declare a winner after choosing the most flattering metric.

1. Record the prior plan or label it missing. Capture assignment unit and method, planned split, start/stop rule, primary outcome, minimum useful effect, and guardrails. Mark metrics or segments added after looking at results as exploratory. Do not pick a statistical method that assumes independent events if assignment is by user, site or another cluster.
2. Check validity before effects: assignment counts versus the planned ratio, consistency and deduplication at assignment grain, eligible exposure and missing data by arm, logging or filter changes, spillover, late outcomes and early peeking. Check assignment imbalance with a design-appropriate method if warranted; distinguish random fluctuation from an unexplained mismatch. If a defect undermines interpretability, do not replace this gate with a confidence interval.
3. State the population and horizon. For a simple binary outcome, show successes/eligible in each arm, absolute difference in percentage points and relative change only when control is nonzero. Use the prechosen uncertainty method when available; report its assumptions and confidence level. If no suitable uncertainty calculation is available, report descriptives only. Interpret an interval that spans useful gains and meaningful harm as inconclusive, not proof of no effect.
4. Check each guardrail against its agreed limit. Do not translate a gain in the primary metric into a rollout recommendation when a guardrail fails or the effect is too uncertain to clear the practical threshold. Preserve a planned multi-metric decision rule; do not silently substitute a new one after seeing results.
5. Classify `invalid or not causal`, `inconclusive`, `do not adopt under stated rule`, or `supports adoption for review`. Use `inconclusive` when the design is valid but imprecision leaves the stated decision unresolved; distinguish a definite guardrail failure. Include the next check and do not change the experiment or roll anything out.

Output: `Decision | assignment validity | A/B counts and effects | uncertainty | guardrails | next check`.

See [worked checks](examples/scenarios.md) for imprecision, a guardrail breach and a non-random pilot.
