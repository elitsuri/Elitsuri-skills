# Walkthrough

All output below is real, captured from the shipped script (v1.1.1)
against the shipped examples at `--now 2026-12-20T12:00:00Z`. The healthy export has
12 queries (balanced en/he, docs/support, howto/troubleshoot), each with
two relevant chunks retrieved at ranks 1-2, claims citing them, declared
metrics that match recomputation, and a baseline that ranked the same
chunks lower — so the candidate improves nDCG/MRR with no recall change.
Note `policy source: file`: for a real gate, pin policy with `--policy`
(embedded policy is exporter-controlled) and pin `"waivers": []`
explicitly, since fields omitted from the file merge in from the
embedded policy. The template lowers `small_sample_warn_below` and
`min_paired_queries_for_significance` to their hard-floor minima (10) so
this 12-query example can pass clean; production eval sets should raise
both.

## Healthy: PASS (exit 0)

```bash
python3 scripts/rag_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
```

```text
RAG Retrieval Quality Gate — PASS
as-of: 2026-12-20T12:00:00Z · generated_at: 2026-12-20T10:00:00Z · environment: prod · policy source: file · fingerprint: fa4c3faf8d190bb9c33f39d7569e1b14a450d8b05e2757c319b12f6af10c468e
checks run: 187 · skipped: 1 {'index_age_not_configured': 1}
failures: 0 · warnings: 0 · waived: 0 · queries: 12 · chunks: 30

Metrics (primary k=5; eligible 12/12 queries have relevant chunks)
- k=1: recall macro 0.5 micro 0.5 · precision macro 1.0 micro 1.0 · precision@returned 1.0 · hit-rate 1.0 · nDCG 1.0
- k=3: recall macro 1.0 micro 1.0 · precision macro 0.666667 micro 0.666667 · precision@returned 0.666667 · hit-rate 1.0 · nDCG 1.0
- k=5: recall macro 1.0 micro 1.0 · precision macro 0.4 micro 0.4 · precision@returned 0.4 · hit-rate 1.0 · nDCG 1.0
- k=10: recall macro 1.0 micro 1.0 · precision macro 0.2 micro 0.2 · precision@returned 0.4 · hit-rate 1.0 · nDCG 1.0
- MRR 1.0 · MAP 1.0 (denominator 12 eligible queries)
- empty-result rate 0.0 (0/12)
- citation coverage 1.0 (24/24 claims; claims on 12/12 queries) · fabricated citations 0
- latency p50 340.0ms p95 400.0ms (12/12 queries) · mean cost/query $0.008 (12/12 queries)

Segments (recall@primary / nDCG@primary, eligible queries)
- language=en: recall 1.0 · nDCG 1.0 · hit 1.0 · eligible 8/8
- language=he: recall 1.0 · nDCG 1.0 · hit 1.0 · eligible 4/4
- source=docs: recall 1.0 · nDCG 1.0 · hit 1.0 · eligible 6/6
- source=support: recall 1.0 · nDCG 1.0 · hit 1.0 · eligible 6/6
- intent=howto: recall 1.0 · nDCG 1.0 · hit 1.0 · eligible 6/6
- intent=troubleshoot: recall 1.0 · nDCG 1.0 · hit 1.0 · eligible 6/6

Regression vs baseline 'previous-release': 12 paired queries
- recall: mean delta 0.0 · wins 0 losses 0 ties 12 · sign-test p None · significance claimed: False
- ndcg: mean delta 0.358071 · wins 12 losses 0 ties 0 · sign-test p 0.000488 · significance claimed: True
- rr: mean delta 0.5 · wins 12 losses 0 ties 0 · sign-test p 0.000488 · significance claimed: True

Findings
- none

Remediation plan (failures first)
- Nothing to remediate.
```

## Breaking: FAIL (exit 1)

`examples/breaking.json` mutates the shape into a bad release: the index
was built from corpus-v6 while the export pins corpus-v7, query-side
embedding is 2.1 against index 2.0, one chunk is an eval-query artifact
exposing gold labels, one answer cites a chunk that was never retrieved,
the he slice retrieves nothing relevant while en looks fine, declared
recall/MRR (0.99) disagree with recomputation, latency and cost blow
their budgets, and the candidate regresses against baseline on every
paired metric — with only 4 non-tied pairs, so no significance is
claimed.

```bash
python3 scripts/rag_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z --format md
```

```markdown
# RAG Retrieval Quality Gate — FAIL

- as-of: 2026-12-20T12:00:00Z · generated_at: 2026-12-20T10:00:00Z · environment: prod · policy source: default · fingerprint: 79c1371a193bd20ff40270f25de1a29292ec5c7faa241ea5533429771d796078
- checks run: 78 · skipped: 1
- failures: 25 · warnings: 2 · waived: 0

## Metrics (honest denominators)

| k | recall macro | recall micro | precision macro | precision micro | hit-rate | nDCG | eligible |
|---|---|---|---|---|---|---|---|
| 1 | 0.416667 | 0.375 | 0.5 | 0.5 | 0.5 | 0.5 | 6/6 |
| 3 | 0.416667 | 0.375 | 0.166667 | 0.166667 | 0.5 | 0.464526 | 6/6 |
| 5 | 0.416667 | 0.375 | 0.1 | 0.1 | 0.5 | 0.464526 | 6/6 |
| 10 | 0.416667 | 0.375 | 0.05 | 0.05 | 0.5 | 0.464526 | 6/6 |

MRR 0.5 · MAP 0.416667 · empty-result rate 0.166667 · citation coverage 0.571429 · latency p50 8000.0ms p95 9500.0ms · mean cost/query $0.09

## Findings

| severity | rule | subject | waived | message |
|---|---|---|---|---|
| fail | chunk-count-mismatch | index:idx-main | no | index declares 99 chunks but 6 were exported |
| fail | citation-coverage | export:export | no | citation coverage 57.14% (4/7 claims cite a retrieved chunk) below the 90.00% floor |
| fail | corpus-version-mismatch | index:idx-main | no | index was built from corpus version 'corpus-v6' but the export pins corpus version 'corpus-v7' |
| fail | cost-budget | metric:cost_per_query_usd | no | mean cost per query $0.09 exceeds the $0.05 budget (6 queries with cost) |
| fail | declared-metric-mismatch | metric:mrr | no | declared mrr = 0.990000 but recomputation from raw data gives 0.500000 (tolerance 0.001) |
| fail | declared-metric-mismatch | metric:recall@5 | no | declared recall@5 = 0.990000 but recomputation from raw data gives 0.416667 (tolerance 0.001) |
| fail | duplicate-content | corpus:corpus | no | 1 extra chunks share a content_hash with another chunk (16.67% of corpus, limit 2.00%) |
| fail | embedding-mismatch | index:idx-main | no | index embedding 'embed-x'@'2.0' != query embedding 'embed-x'@'2.1' |
| fail | empty-result-rate | export:export | no | empty-result rate 16.67% (1/6) exceeds the 5.00% limit |
| fail | eval-leakage | corpus:c5 | no | chunk c5: chunk origin is 'eval_query', not 'corpus'; chunk metadata exposes gold labels for queries ['q1'] |
| fail | fabricated-citation | query:q1 | no | query q1 answer cites 1 chunk(s) not retrieved for that query: ['c9-ghost'] (1 not in the corpus at all) |
| fail | latency-budget | metric:latency_p50_ms | no | latency p50 8000.0ms exceeds the 2000ms budget |
| fail | latency-budget | metric:latency_p95_ms | no | latency p95 9500.0ms exceeds the 5000ms budget |
| fail | metric-floor | metric:hit_rate@5 | no | hit_rate@5 = 0.5000 is below the policy floor 0.8000 (eligible denominator 6/6 queries) |
| fail | metric-floor | metric:ndcg@5 | no | ndcg@5 = 0.4645 is below the policy floor 0.6000 (eligible denominator 6/6 queries) |
| fail | metric-floor | metric:precision@5 | no | precision@5 = 0.1000 is below the policy floor 0.2000 (eligible denominator 6/6 queries) |
| fail | metric-floor | metric:recall@5 | no | recall@5 = 0.4167 is below the policy floor 0.7000 (eligible denominator 6/6 queries) |
| fail | regression-drop | metric:mrr | no | mrr mean paired delta -0.5000 vs baseline 'previous-release' exceeds the 0.0200 drop tolerance (0 wins / 3 losses / 3 ties over 6 paired queries) |
| fail | regression-drop | metric:ndcg@5 | no | ndcg@5 mean paired delta -0.5355 vs baseline 'previous-release' exceeds the 0.0200 drop tolerance (0 wins / 4 losses / 2 ties over 6 paired queries) |
| fail | regression-drop | metric:recall@5 | no | recall@5 mean paired delta -0.5833 vs baseline 'previous-release' exceeds the 0.0200 drop tolerance (0 wins / 4 losses / 2 ties over 6 paired queries) |
| fail | segment-floor | segment:intent=howto:recall | no | segment intent=howto recall@5 = 0.4167 below the slice floor 0.5000 (6 eligible queries) |
| fail | segment-floor | segment:language=he:ndcg | no | segment language=he ndcg@5 = 0.0000 below the slice floor 0.4000 (3 eligible queries) |
| fail | segment-floor | segment:language=he:recall | no | segment language=he recall@5 = 0.0000 below the slice floor 0.5000 (3 eligible queries) |
| fail | segment-floor | segment:source=docs:recall | no | segment source=docs recall@5 = 0.4167 below the slice floor 0.5000 (6 eligible queries) |
| fail | stale-index | index:idx-main | no | index built_at 2026-12-10T08:00:00Z predates corpus updated_at 2026-12-18T08:00:00Z |
| warn | regression-small-sample | baseline:baseline | no | only 4 non-tied paired queries (significance needs 20); deltas are reported without significance claims |
| warn | small-eval-set | export:export | no | only 6 queries (warn below 30); metrics are directional, not confident |

## Remediation plan

- [fail] **metric-floor** x4: Improve retrieval (chunking, embeddings, reranking, hybrid search) or revisit the floor in the pinned policy.
- [fail] **segment-floor** x4: Investigate the failing slice specifically; a strong average must not hide a broken segment.
- [fail] **empty-result-rate** x1: Check index coverage, filters, and query preprocessing for the empty queries.
- [fail] **duplicate-content** x1: Deduplicate the corpus; duplicate chunks waste top-k slots and distort metrics.
- [fail] **eval-leakage** x1: Remove eval queries/gold labels from index metadata and corpus; re-run on a clean index. Metrics from a leaked index are invalid.
- [fail] **fabricated-citation** x1: Constrain generation to cite only retrieved chunks; treat non-retrieved citations as fabrication.
- [fail] **citation-coverage** x1: Require citations per claim in the generation prompt/format, or drop uncited claims.
- [fail] **corpus-version-mismatch** x1: Rebuild the index from the pinned corpus version, or pin the version actually indexed.
- [fail] **stale-index** x1: Rebuild/refresh the index from the current corpus.
- [fail] **chunk-count-mismatch** x1: Export the complete chunk list or correct the declared count.
- [fail] **embedding-mismatch** x1: Embed queries with exactly the model/version used to build the index; mismatched vectors invalidate retrieval.
- [fail] **latency-budget** x2: Profile retrieval/reranking latency, or revisit the budget in the pinned policy.
- [fail] **cost-budget** x1: Reduce per-query cost (smaller reranker, caching, fewer candidates) or revisit the budget.
- [fail] **declared-metric-mismatch** x2: Fix the exporter's metric computation; declared aggregates are cross-checked, never trusted.
- [fail] **regression-drop** x3: Investigate the per-query losses versus baseline before shipping the candidate.
- [warn] **small-eval-set** x1: Grow the labeled eval set; treat current metrics as directional only.
- [warn] **regression-small-sample** x1: Do not claim statistical significance; grow the paired eval set.
```
