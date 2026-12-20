# RAG Retrieval Quality Gate

Version 1.1.1.

Offline gate for RAG retrieval releases: given a normalized JSON export of
an evaluation run (queries, graded qrels, ranked retrieved lists, answer
claims with citations, corpus chunk list, index/embedding identity), it
recomputes recall@k, precision@k, hit-rate@k, MRR, MAP and graded nDCG@k
from the raw data — declared aggregates are cross-checked, never trusted —
and returns PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL with
per-segment slice floors, citation-grounding and eval-leakage checks,
paired baseline regression with eligible-only denominators and honest
small-sample statistics, latency/cost budgets with partial-evidence
floors (claims/cost/latency on a sliver of queries never passes clean),
honest denominators, hard floors on every gate threshold, and a
prioritized remediation plan.

## Usage

```bash
# Gate an export (exit 0 clean PASS, 1 fail/warnings/waivers, 2 input error)
python3 scripts/rag_guard.py check export.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
python3 scripts/rag_guard.py check export.json --format json --masked
python3 scripts/rag_guard.py check export.json --baseline baseline-export.json

# Canonical fingerprint (order-insensitive; retrieved rank order preserved)
python3 scripts/rag_guard.py fingerprint export.json

# Explain a rule
python3 scripts/rag_guard.py explain fabricated-citation
```

Pin policy with `--policy` for a real gate: an embedded policy is
exporter-controlled, and fields absent from the policy file merge in from
the embedded one — pin `"waivers": []` explicitly. Hard floors clamp
weakening attempts and fail the gate either way.

## Examples

```bash
python3 scripts/rag_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
# verdict: PASS (exit 0)

python3 scripts/rag_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
# verdict: FAIL (exit 1) — leakage, fabricated citation, broken he slice,
# declared-metric mismatch, embedding/version mismatch, regression drop...
```

See `examples/walkthrough.md` for real captured output.

## Policy

See `templates/policy-template.json`. Keys: `primary_k`, `k_values`,
metric floors (`min_recall_at_primary`, `min_precision_at_primary`,
`min_hit_rate_at_primary`, `min_ndcg_at_primary`, `min_mrr`, `min_map`),
slice floors (`segment_min_recall`, `segment_min_ndcg`,
`segment_min_queries`), `max_empty_result_rate`,
`min_citation_coverage`, `max_nonrelevant_citation_rate`, latency/cost
budgets (`max_latency_p50_ms`, `max_latency_p95_ms`,
`max_cost_per_query_usd`, `max_total_cost_usd`), corpus hygiene rates, evidence floors (`min_claim_evidence_rate`,
`min_cost_evidence_rate`, `min_latency_evidence_rate`), regression drop
tolerances (`max_recall_drop`, `max_ndcg_drop`,
`max_mrr_drop`, `min_paired_queries_for_significance`,
`significance_alpha`), freshness (`max_export_age_hours`,
`future_tolerance_minutes`, `max_index_age_hours`),
`declared_metric_tolerance`, `small_sample_warn_below`,
`waiver_max_days`, and `waivers` (exact rule + typed subject, substantive
reason — filler like `foo bar baz qux` is rejected — independent
approver under Unicode-aware folding including initials (`A. Smith`
cannot approve `Alice Smith`), strict expiry; integrity findings can
never be waived; a waived run is never a clean PASS). `--masked`
redacts many-segment dotted ids and repr-escaped tokens too, and
never echoes unknown `--policy` field names to stderr.

## Tests

```bash
python3 -m unittest discover -s tests  # 237 tests
```

Stdlib only, read-only, no network, no API keys. Full export schema,
metric definitions, rule catalog, hard floors and limitations:
`docs/protocol.md`.
