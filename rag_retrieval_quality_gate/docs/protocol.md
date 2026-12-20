# RAG Retrieval Quality Gate — Protocol

Offline, read-only gate over one normalized JSON export. Stdlib only, no
network, no API keys, no file writes. This document is the contract:
export schema, metric definitions, rule catalog, policy hard floors,
waiver rules, masking, fingerprint, exit codes, and honest limits.

## Exit codes and verdicts

| Exit | Meaning |
|---|---|
| 0 | `PASS` — clean: no failures, no warnings, no waived findings |
| 1 | `FAIL`, `PASS_WITH_WARNINGS`, or `PASS_WITH_WAIVERS` |
| 2 | Usage/input error (clean message on stderr, never a traceback) |

Input errors (exit 2): unreadable/invalid JSON, duplicate JSON keys,
`NaN`/`Infinity`/`1e999`, nesting > 100 levels, lone surrogates, invalid
UTF-8, file > 5 MB, top level not an object, missing/naive/invalid
`generated_at`, naive `--now`, malformed `--policy` file, and
plausibility-cap violations (queries > 10,000; chunks > 20,000;
retrieved/relevant/claims per query > 1,000; citations per claim > 100;
JSON integers over 18 digits or magnitude over 10^15 — a 5001-digit
integer or a 10^400 latency is a clean input/schema error, never an
OverflowError/ValueError traceback; every numeric field and policy value
is magnitude-capped).

Everything else wrong with the export is a *finding* in the report, so
one run surfaces every problem at once. Findings have severity `fail` or
`warn`; integrity findings (marked †) can never be waived.

## Export schema

Unknown fields anywhere are `schema-validation` failures. Booleans are
never accepted as numbers. Only these scalars may be `null`:
`index.built_at`, `index.chunk_count`, `corpus.updated_at`,
`corpus.chunk_count`, `chunk.normalized_hash`, `chunk.source`,
`chunk.text`, `chunk.metadata`, `query.text`, `query.text_hash`,
`query.embedding_model`, `query.embedding_version`, `retrieved[].score`,
`retrieved[].rank`, `query.answer`, `query.cost_usd`, `baseline`,
`baseline.label`, `baseline result.relevant`, `declared_metrics`,
`policy`, and policy `max_total_cost_usd` / `max_index_age_hours`.
Present-but-null objects/lists elsewhere fail.

### Top level

| Field | Type | Notes |
|---|---|---|
| `generated_at` | string, required | ISO-8601 with UTC offset |
| `environment` | string, required | e.g. `prod`; masked in shareable reports |
| `index` | object, required | see below |
| `corpus` | object, required | see below |
| `query_embedding` | object, required | `{model, version}` used to embed queries |
| `queries` | list, required | evaluation queries |
| `baseline` | object or null | embedded baseline `{label, results}` |
| `declared_metrics` | object or null | exporter aggregates, cross-checked |
| `policy` | object or null | embedded policy (exporter-controlled; prefer `--policy`) |

### `index`

`index_id`, `corpus_version`, `embedding_model`, `embedding_version`
(required strings); `built_at` (timestamp or null), `chunk_count`
(non-negative int or null).

### `corpus`

`version` (required string), `updated_at`, `chunk_count`, and `chunks`:
each chunk has `chunk_id`, `doc_id`, `content_hash` (required),
optional `normalized_hash` (hash of normalized text, for near-duplicate
detection), `source`, `text` (used only for leakage containment; never
echoed in reports), and `metadata`:
{origin, contains_query_ids, gold_for_query_ids}` — the index-metadata
surface where leakage hides. `origin` must be `"corpus"` when present
(matched case-insensitively and ignoring surrounding whitespace, so
`"Corpus"` is not leakage).
Any non-empty `contains_query_ids`/`gold_for_query_ids` is leakage,
even when the named ids are outside this eval set: gold labels do not
belong in index metadata at all.

### `queries[]`

| Field | Notes |
|---|---|
| `query_id` | required, unique |
| `text`, `text_hash` | optional; used for leakage detection, never echoed |
| `language`, `source`, `intent` | required segment dimensions; values are case/whitespace-normalized (`He` = `he`, one slice) |
| `embedding_model`, `embedding_version` | optional per-query override; must match the index |
| `relevant` | required list of `{chunk_id, grade}`, grade int 0–5; grade ≥ 1 is relevant, 0 is judged non-relevant |
| `retrieved` | required list in rank order of `{chunk_id, score?, rank?}` (bare chunk-id strings accepted); duplicate chunks hit only once |
| `answer` | `{claims: [{claim_id, citations: [chunk_id]}]}` or null |
| `latency_ms` | required number 0–3,600,000 |
| `cost_usd` | number 0–1000 or null |

### `baseline`

`{label, results: [{query_id, retrieved: [chunk_id | {chunk_id}],
relevant?}]}`. Alternatively pass `--baseline other-export.json` and its
queries become the baseline. Supplying both is `ambiguous-baseline`†.
If baseline `relevant` is present it must equal the candidate qrels
exactly (`baseline-qrels-mismatch`†); if absent, candidate qrels are used
for both sides. Baseline retrieved lists are validated like candidate
lists: chunk ids outside the corpus are `dangling-reference`† and
repeats are `duplicate-retrieved`, both with subject type `baseline`.

### `declared_metrics`

Any of `recall_at_k`, `precision_at_k`, `hit_rate_at_k`, `ndcg_at_k`
(objects mapping k as a string `"1"`–`"100"` to a rate), `mrr`, `map`,
`empty_result_rate`, `citation_coverage` (rates). Each is recomputed
from raw data (including k values outside `k_values`) and compared
within `declared_metric_tolerance`; disagreement — or declaring a metric
that is undefined on the raw data — is `declared-metric-mismatch`†.

## Metric definitions

For a query with qrels `grade(chunk)` and retrieved list in rank order
(repeated chunks count once, at their first rank):

- **recall@k** = relevant chunks in top-k / total relevant chunks.
  Undefined when the query has no relevant chunks.
- **precision@k** = relevant in top-k / **k** (returning fewer than k is
  penalized). **precision@returned** = relevant in top-k /
  min(k, returned), reported alongside; undefined for empty results.
  Its denominator counts returned slots *including duplicates*, while
  the numerator deduplicates hits, so duplicate retrieved chunks depress
  precision@returned. Declared `precision_at_k` is compared against
  **macro precision@k** (denominator k, averaged over all queries), not
  precision@returned and not micro precision.
- **hit-rate@k** = 1 if any relevant chunk is in top-k, else 0.
  Undefined with no relevant chunks.
- **reciprocal rank** = 1 / rank of first relevant chunk (full list),
  0 if none. **MRR** = mean over eligible queries.
- **average precision** = (Σ over relevant hits of precision@rank) /
  total relevant. **MAP** = mean over eligible queries.
- **DCG@k** = Σ (2^grade − 1) / log2(rank + 1) over top-k.
  **nDCG@k** = DCG@k / ideal DCG@k (grades sorted descending).
  Undefined when ideal DCG is 0.
- **Macro** aggregates average per-query values over eligible queries
  (≥ 1 relevant chunk) for recall/hit-rate/nDCG/MRR/MAP, and over all
  queries for precision. **Micro recall@k** = total hits@k / total
  relevant; **micro precision@k** = total hits@k / (queries × k). Every
  aggregate ships its denominator.
- **Empty-result rate** = queries with an empty retrieved list / all
  queries.
- **Citation coverage** = claims citing ≥ 1 chunk retrieved for that
  query / all claims. A citation to a non-retrieved chunk is fabricated
  (counted separately, integrity failure per query). The
  non-relevant-citation rate is retrieved-but-non-relevant citations /
  retrieved citations.
- **Evidence rates**: fraction of queries carrying answer claims
  (`claim_evidence_rate`), `cost_usd` (`cost_evidence_rate`), and valid
  `latency_ms` (`latency_evidence_rate`), each with its n/N denominator
  in the report. Below `min_claim_evidence_rate` /
  `min_cost_evidence_rate` (default 0.9) / `min_latency_evidence_rate`
  (default 1.0) the run fails (`partial-*-evidence`): partial evidence
  never earns a clean PASS. Zero evidence at all is the
  `missing-*-evidence` warning instead.
- **Latency** percentiles use nearest-rank (p50/p95/p99) over queries
  with valid latency. **Cost** is mean/total/max over queries with
  exported `cost_usd`.
- **Segments**: for each of language/source/intent and each value,
  recall@primary, nDCG@primary, hit-rate, empty rate, and eligible/total
  counts. Floors apply when eligible queries ≥ `segment_min_queries`;
  smaller slices warn (`small-segment`) instead of passing silently.
- **Regression**: paired queries (present on both sides) with per-query
  deltas for recall@primary, nDCG@primary, reciprocal rank, over
  **eligible paired queries only** (≥ 1 relevant chunk) for every metric,
  reciprocal rank included: no-relevant queries are excluded and counted
  (`excluded_no_relevant_queries`), never 0−0 ties diluting the mean.
  Report: mean/median delta, wins/losses/ties (ε = 1e-12), two-sided
  sign test p (exact binomial for n ≤ 1000; continuity-corrected normal
  approximation above, labeled `sign_test_method`; when p underflows a
  double, `sign_test_p_display` reports the bound `<1e-300`, never a
  fake exact 0), Wilcoxon signed-rank (tie-averaged ranks; `p_approx`
  from the tie- and continuity-corrected normal approximation,
  computed via erfc so the far tail stays accurate, with
  `p_approx_display` reporting `<1e-300` when it underflows).
  Significance is claimed only when non-tied pairs ≥
  `min_paired_queries_for_significance` and sign-test p <
  `significance_alpha`; otherwise the report says so explicitly.

Score ties keep exported rank order (the gate does not re-rank) and are
counted in `metrics.score_tie_pairs`. Scores increasing down the list
warn (`score-order`, comparing consecutive non-null scores so a null
cannot hide an increase); a declared `rank` that disagrees with list
position warns (`rank-mismatch`). Hash comparisons (duplicate content,
near-duplicates, leakage hash equality) are case-insensitive, and
leakage text containment is punctuation/whitespace-normalized
(`please ?` matches `please?`).

## Rule catalog

† = integrity, unwaivable. `python3 scripts/rag_guard.py explain RULE`
prints the same information.

| Rule | Severity | Meaning |
|---|---|---|
| `schema-validation`† | fail | unknown/mistyped/null field, bad grade/latency/cost, missing required field |
| `duplicate-id`† | fail | duplicate query/chunk/claim/qrel/baseline id (first copy kept) |
| `dangling-reference`† | fail | retrieved/qrel chunk not in the exported corpus |
| `empty-export`† | fail | no queries or no chunks |
| `stale-export` | fail | `generated_at` older than `max_export_age_hours` |
| `future-export`† | fail | `generated_at` in the future beyond tolerance |
| `policy-hard-floor`† | fail | policy value beyond a hard floor (clamped, not applied) |
| `policy-validation`† | fail | embedded policy malformed (bad fields ignored) |
| `waiver-invalid`† | fail | waiver malformed/expired/self-approved/integrity rule |
| `waiver-unused` | warn | waiver matches no finding |
| `metric-floor` | fail | aggregate metric below its policy floor (subject: metric name) |
| `segment-floor` | fail | slice recall/nDCG below floor (subject: `dim=value:metric`) |
| `small-eval-set` | warn | fewer queries than `small_sample_warn_below` |
| `small-segment` | warn | slice too small to enforce its floor |
| `empty-result-rate` | fail | empty results above `max_empty_result_rate` |
| `duplicate-content` | warn/fail | same `content_hash` under multiple chunk ids; fails above `max_duplicate_content_rate` |
| `near-duplicate-content` | warn/fail | same `normalized_hash`, different content; fails above `max_near_duplicate_rate` |
| `eval-leakage`† | fail | eval data in index/corpus (metadata, origin, hash equality, query-text containment) |
| `fabricated-citation`† | fail | citation to a chunk not retrieved for that query |
| `citation-coverage` | fail | coverage below `min_citation_coverage` |
| `nonrelevant-citation` | warn | retrieved-but-non-relevant citations above limit |
| `missing-citation-evidence` | warn | no claims exported; grounding unchecked (skipped counted) |
| `missing-cost-evidence` | warn | no `cost_usd`; cost budget unchecked (skipped counted) |
| `partial-citation-evidence` | fail | claims on a fraction of queries below `min_claim_evidence_rate` |
| `partial-cost-evidence` | fail | `cost_usd` on a fraction of queries below `min_cost_evidence_rate` |
| `partial-latency-evidence` | fail | valid `latency_ms` on a fraction of queries below `min_latency_evidence_rate` |
| `corpus-version-mismatch` | fail | `index.corpus_version` ≠ `corpus.version` |
| `stale-index` | fail | index built before corpus update, or older than `max_index_age_hours` |
| `chunk-count-mismatch` | fail | declared chunk count ≠ exported chunks |
| `embedding-mismatch`† | fail | query-side vs index-side embedding model/version differ |
| `score-order` | warn | scores increase down the retrieved list |
| `duplicate-retrieved` | warn | chunk repeated in one retrieved list |
| `rank-mismatch` | warn | declared rank ≠ list position |
| `no-relevant-query` | warn | queries without relevant chunks above `max_no_relevant_rate` |
| `latency-budget` | fail | p50/p95 above budget (subjects `latency_p50_ms`, `latency_p95_ms`) |
| `cost-budget` | fail | mean/total cost above budget |
| `declared-metric-mismatch`† | fail | declared aggregate ≠ recomputation |
| `regression-drop` | fail | mean paired delta below −tolerance (subjects `recall@k`, `ndcg@k`, `mrr`) |
| `regression-small-sample` | warn | too few non-tied pairs for significance |
| `unpaired-baseline-query` | warn | query on only one side of the comparison |
| `baseline-qrels-mismatch`† | fail | baseline qrels ≠ candidate qrels |
| `ambiguous-baseline`† | fail | embedded baseline and `--baseline` both supplied |

## Policy

Resolution order: defaults ← embedded `policy` ← `--policy` file
(field-wise; `waivers` replace rather than merge when present in the
file). `policy_source` in the report is `default`, `embedded`, `file`,
or `file+embedded`. For a real gate, pin `--policy` (including
`"waivers": []`) so the exporter cannot move the goalposts. Unknown
policy fields are rejected: embedded → `policy-validation` finding,
file → exit 2. There are no check-disable toggles.

Defaults live in `templates/policy-template.json` (the template lowers
`small_sample_warn_below` and `min_paired_queries_for_significance` to
their hard-floor minima so the 12-query example can pass clean; raise
them for production eval sets).

### Hard floors (clamp + `policy-hard-floor` failure)

| Field | Bound |
|---|---|
| `waiver_max_days` | ≤ 90 |
| `declared_metric_tolerance` | ≤ 0.01 |
| `max_export_age_hours` | ≤ 168 |
| `future_tolerance_minutes` | ≤ 60 |
| `min_paired_queries_for_significance` | ≥ 10 |
| `small_sample_warn_below` | ≥ 10 |
| `segment_min_queries` | ≤ 20 |
| `max_recall_drop` / `max_ndcg_drop` / `max_mrr_drop` | ≤ 0.25 |
| `min_citation_coverage` | ≥ 0.5 |
| `segment_min_recall` / `segment_min_ndcg` | ≥ 0.3 / ≥ 0.2 |
| `min_recall_at_primary` / `min_ndcg_at_primary` / `min_hit_rate_at_primary` | ≥ 0.2 |
| `min_mrr` / `min_map` | ≥ 0.1 |
| `min_precision_at_primary` | ≥ 0.05 |
| `max_empty_result_rate` | ≤ 0.5 |
| `significance_alpha` | ≤ 0.1 |
| `max_latency_p50_ms` / `max_latency_p95_ms` | ≤ 60,000 / ≤ 120,000 |
| `max_cost_per_query_usd` / `max_total_cost_usd` | ≤ 10 / ≤ 100,000 |
| `max_index_age_hours` | ≤ 8,760 |
| `max_nonrelevant_citation_rate` | ≤ 0.9 |
| `max_no_relevant_rate` | ≤ 0.5 |
| `max_duplicate_content_rate` / `max_near_duplicate_rate` | ≤ 0.2 / ≤ 0.3 |
| `min_claim_evidence_rate` / `min_cost_evidence_rate` / `min_latency_evidence_rate` | ≥ 0.5 |

`primary_k` must be 1–100 and is always included in `k_values`
(k values 1–100). Every gate threshold has a hard floor: an embedded
policy setting absurd budgets (latency 1e9 ms, cost $999/query) clamps
to the bound, fails `policy-hard-floor`, and the clamped budget is what
the export is judged against.

## Waivers

```json
{"rule": "segment-floor", "subject_type": "segment",
 "subject_id": "language=he:recall",
 "reason": "Hebrew corpus rebuild already scheduled",
 "requested_by": "alice", "approved_by": "bob",
 "expires_on": "2027-01-15"}
```

- Exact `rule` + `subject_type` + `subject_id` match; one waiver waives
  exactly one finding. Subjects are unique per finding (segment floors
  carry the metric; latency/metric/regression subjects carry the metric
  name).
- `reason` substantive: ≥ 12 characters, ≥ 3 distinct words, ≥ 2
  words of ≥ 4 characters, ≥ 8 distinct alphanumeric characters, and
  no repeated-pattern filler (majority repeated-character words like
  `aaa bbb ccc ddd`, majority filler/sequential words like
  `foo bar baz qux` or `abcd efgh ijkl mnop`; `aaaaaaaaaaaa` is
  rejected, a real reason mentioning a test corpus is not).
  `approved_by` ≠ `requested_by` under Unicode-aware folding (NFKD,
  combining marks stripped, casefold, letters/digits of any script
  kept): `álice` is `alice`, distinct Hebrew names stay distinct, and
  first-name-vs-full-name, digit-suffix or initial variants (`alice`
  vs `alice smith`, `alice` vs `alice1`, `A. Smith` vs `Alice Smith`,
  `Alice S.` vs `Alice Smith`) count as the same person, while
  distinct full names sharing a first name (`Alice Smith` vs
  `Alice Jones`, `A. Jones` vs `Alice Smith`) do not.
- `expires_on` strict `YYYY-MM-DD`, in the future relative to `--now`,
  within `waiver_max_days`.
- Integrity (†) rules can never be waived. Invalid waivers fail
  (`waiver-invalid`); unused waivers warn (`waiver-unused`).
- Waived findings stay in the report with their waiver; the verdict is
  at best `PASS_WITH_WAIVERS` (exit 1), never a clean PASS.

## Masked report

`--masked` produces a shareable report, structurally and in a single
linear pass over the report (no per-identifier regex; masking a
2,000-query report takes well under a second): query/chunk/doc/claim/
segment/index ids become stable type-scoped pseudonyms (`query-1`,
`chunk-3`, `segment-2`, …) consistently in subjects, messages, evidence,
segment keys, and per-query deltas; corpus/index versions, embedding
model/version strings of any length (single-character included),
environment, baseline label, and baseline query/chunk ids (embedded or
`--baseline`) are redacted; chunk metadata origin/source and content/
normalized/text hashes are redacted; waiver people/reasons/subjects are
redacted (known metric subjects such as `latency_p50_ms` stay readable);
every exporter free-form token echoed in findings — unknown schema,
policy, and waiver field names, invalid waiver rules — is redacted,
including many-segment dotted ids/field names matched whole (no
atom-count cap on the join; it is bounded by candidate length) and
repr-escaped forms (messages embed tokens via `!r`, so a backslash,
newline or quote in a field name reaches the message escaped and is
redacted in that form too); segment slice keys stay distinct. In
masked mode an unknown `--policy` field is also never echoed to
stderr (the input error shows `<redacted-value>`), and duplicate JSON
keys are redacted the same way. The fingerprint becomes `masked` so a
candidate export cannot be confirmed against a shared report. Query and
chunk text are never echoed, masked or not.

## Fingerprint

SHA-256 over canonical JSON of: the export without `generated_at` and
embedded `policy`, plus the effective (clamped) policy, the attempted
(pre-clamp, defaults-merged) policy, and — when supplied — the external
`--baseline` export (without its `generated_at`/`policy`; an embedded
baseline is already inside the export). Canonicalization sorts object
keys and id-keyed collections (queries, chunks, claims, qrels, baseline
results), citation/id lists, and the waivers list (waiver order is not
semantic); **retrieved order is preserved** because rank is semantic.
Restating a policy default does not change the fingerprint; any
weakening attempt does, even one that clamps to the same effective
value, and swapping the external baseline does too.

## Report shape

JSON reports carry: `verdict`, `as_of`, `generated_at`, `environment`,
`policy_source`, `primary_k`, `k_values`, `fingerprint`, `summary`
(checks run, skipped checks by reason, failure/warning/waived counts,
query/chunk counts), `metrics` (per-k macro/micro with denominators,
MRR/MAP, empty rate, score tie pairs), `segments`, `citations`,
`latency`, `cost`, `corpus`, `index`, `regression` (or null),
`findings` (rule, severity, integrity, subject, message, evidence,
waived), and `remediation` (failures first, grouped by rule with
subjects and the fix). Text and Markdown formats render the same data.

## Honest limits

- The gate judges the export, not the live system. Omitted
  queries/qrels/claims surface only as empty/small/missing-evidence
  findings; the gate cannot invent what was not exported.
- Relevance grades are taken as given; label quality is out of scope.
- Leakage detection covers the documented signals (index metadata,
  origin, hash equality, full query-text containment for queries ≥ 20
  normalized characters). Paraphrased or partial leakage is not
  detectable offline.
- Near-duplicate detection requires exporter-supplied
  `normalized_hash`; without it the check is counted as skipped.
- Wilcoxon p is a normal approximation (`p_approx`, underflow bound
  in `p_approx_display`); the sign test is
  exact up to n=1000 and a labeled normal approximation above. Neither
  is claimed significant below the paired-sample floor.
- Latency and cost are as exported; nothing is measured live.
- A PASS means the exported evidence clears the pinned policy — not
  that answers are correct. Pair this gate with answer-quality
  evaluation for generation.
