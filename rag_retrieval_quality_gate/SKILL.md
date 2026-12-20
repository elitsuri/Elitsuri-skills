---
name: rag-retrieval-quality-gate
description: Gate a RAG retrieval release offline over a normalized JSON export — recompute recall@k, precision@k (and precision@returned), hit-rate@k, MRR, MAP and graded nDCG@k from raw qrels and ranked lists, never trusting declared aggregates (mismatch is an unwaivable integrity failure), macro/micro aggregates with honest eligible denominators, per-segment language/source/intent slice floors so a strong average cannot hide a broken slice, citation-grounding coverage with citations to non-retrieved chunks treated as fabrication, corpus hygiene (duplicate/near-duplicate chunks, train/eval leakage via index metadata, query-text hashes or embedded query text, stale index vs pinned corpus version, embedding model/version mismatch between index and query side), baseline-vs-candidate paired regression with eligible-only denominators, exact sign test (normal approximation above n=1000, underflow reported as a bound), Wilcoxon signed-rank (underflow reported as a bound) and small-sample honesty (no significance claims on tiny n), latency p50/p95 and cost-per-query budgets with partial-evidence floors so claims/cost/latency measured on a sliver of queries never earns a clean PASS, empty-result rate, strict schema (unknown fields, present-but-null, booleans-as-numbers, duplicate ids, dangling references incl. baseline retrieved lists, plausibility caps incl. hostile integer magnitudes, non-finite numbers, stale/future/empty exports never clean-PASS), hard floors on every gate threshold the export cannot weaken, audited expiring waivers (Unicode-aware approver folding incl. initials, filler reasons rejected) that never yield a clean PASS and never waive integrity findings, a structurally masked shareable report (ids pseudonymized; origin, unknown field names, baseline ids, single-character model/version tokens, many-segment dotted ids and repr-escaped tokens redacted, unknown --policy fields never echoed to stderr; single-pass linear masking), a canonical order-insensitive fingerprint (waiver order and external baseline included), and a prioritized remediation plan. Offline, read-only, no API keys, no network.
version: 1.1.1
---

# RAG Retrieval Quality Gate

Use this skill before shipping a retrieval change (chunking, embedding
model, index rebuild, reranker, hybrid weights, filters): given a
normalized JSON export of the evaluation run (schema in
`docs/protocol.md`), it recomputes every metric from the raw per-query
data and decides PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL.
It never calls an embedding or LLM API, never touches the network, and
never writes a file.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** Exit `0` is a clean PASS
  only; `1` is FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS; `2` is an
  input/usage error: invalid JSON, duplicate keys, NaN/Infinity (including
  `1e999`), nesting over 100 levels, lone surrogates, invalid UTF-8,
  input over 5 MB, plausibility-cap violations (queries, chunks, retrieved
  lists, hostile integer magnitudes — a 10^400 latency or a 5001-digit
  JSON integer is a clean error, never an OverflowError traceback), a
  malformed `--policy` file, missing/naive `generated_at`,
  naive `--now` — always a clean error, never a traceback.
- **Unknown or missing data fails closed.** An unknown field anywhere, a
  wrong type (booleans are not numbers), or a present-but-null
  object/list is a FAIL finding (`schema-validation`), never silently
  ignored; only named nullable scalars may be `null` (listed in
  `docs/protocol.md`). Duplicate query/chunk/claim/qrel ids keep the
  first copy and fail. References to chunks outside the exported corpus
  fail (`dangling-reference`). An export with no queries or no chunks
  FAILs (`empty-export`): empty proves nothing. Missing evidence never
  earns a clean PASS: no answer claims means citation grounding is
  unchecked (`missing-citation-evidence` warning, counted as skipped);
  no per-query cost means the cost budget is unchecked
  (`missing-cost-evidence`). *Partial* evidence fails outright: claims,
  cost, or valid latency on only a fraction of queries below the
  evidence floors (`min_claim_evidence_rate` /
  `min_cost_evidence_rate` default 0.9, `min_latency_evidence_rate`
  default 1.0, hard floor 0.5 each) is `partial-*-evidence` — coverage
  measured on 1 of 12 queries proves nothing about the other 11. Every
  evidence rate ships its n/N denominator.
- **Declared aggregates are cross-checked, never trusted.** Every metric
  is recomputed from raw qrels + ranked lists. A `declared_metrics`
  value that disagrees with recomputation beyond the policy tolerance is
  `declared-metric-mismatch`, an unwaivable integrity failure — a lying
  or buggy exporter cannot inflate its own score.
- **Honest denominators.** Recall, hit-rate, MRR, MAP and nDCG are
  macro-averaged over *eligible* queries (at least one relevant chunk,
  grade ≥ 1); queries without relevant chunks are counted and reported,
  never silently dropped or counted as zeros. Precision@k uses
  denominator k (returning fewer than k is penalized) and
  precision@returned is reported alongside (denominator
  min(k, returned) counting duplicate slots, while hits are deduplicated
  — duplicates therefore depress it; declared `precision_at_k` is
  compared against macro precision@k, denominator k). Micro
  recall/precision are
  reported next to macro so a few relevant-heavy queries cannot hide.
  A repeated chunk in one retrieved list hits only once. Score ties keep
  the exported rank order and are counted (`score_tie_pairs`); scores
  that increase down the list warn (`score-order`, compared across null
  scores so a null cannot hide an increase). Segment values are
  case/whitespace-normalized (`He` and `he` are one slice).
- **A strong average cannot hide a broken slice.** Recall@primary and
  nDCG@primary floors are enforced per language, per source, and per
  intent segment. Slices with too few eligible queries warn
  (`small-segment`) instead of silently passing — and policy cannot
  raise that threshold past the hard cap to exempt slices.
- **Citations must ground in what was retrieved.** Coverage is the share
  of answer claims citing at least one chunk retrieved *for that query*.
  Citing a chunk that was not retrieved — even one that exists in the
  corpus — is `fabricated-citation`, unwaivable. Citations to retrieved
  but non-relevant chunks are measured separately
  (`nonrelevant-citation`).
- **Leakage invalidates the run.** Eval query ids or gold labels in chunk
  index metadata (any ids at all — naming queries outside this eval set
  is not an evasion), a chunk whose origin is not `corpus` (matched case-insensitively, so `Corpus` is not leakage), a chunk hash
  equal to an eval query's text hash (hash comparison is
  case-insensitive), or chunk text containing a full eval query text
  (containment is punctuation/whitespace-normalized, so `please ?` does
  not evade `please?`) are `eval-leakage`, unwaivable. Corpus hygiene also
  covers duplicate content (same `content_hash`) and near-duplicates
  (same `normalized_hash`, different content), index/corpus version
  pinning, stale index (built before the corpus update, or older than
  the policy index-age limit), declared chunk-count mismatch, and
  embedding model/version mismatch between index side and query side
  (including per-query overrides) — mismatched vectors invalidate
  retrieval, so that one is integrity too.
- **Regression is paired and statistically honest.** Baseline (embedded
  `baseline.results` or a second export via `--baseline`) is compared
  per query on identical qrels — differing baseline qrels are an
  integrity failure, and baseline retrieved lists are validated for
  dangling/duplicate chunks like candidate lists. Mean paired deltas
  for recall@primary, nDCG@primary and reciprocal rank gate against
  drop tolerances over *eligible* paired queries only (no-relevant
  queries are excluded and counted, never 0−0 ties diluting the mean);
  wins/losses/ties, the two-sided sign test (exact for n ≤ 1000,
  continuity-corrected normal approximation above, underflow reported
  as a `<1e-300` bound, never a fake exact 0), and Wilcoxon signed-rank
  (tie-averaged ranks, normal approximation via erfc;
  `p_approx_display` likewise reports `<1e-300` on underflow) are reported, but
  significance is only
  *claimed* when non-tied pairs reach the policy minimum (hard floor
  10) and p < alpha. Tiny samples warn (`regression-small-sample`)
  instead of dressing noise up as proof.
- **Policy cannot weaken the gate — pin it with `--policy`.** An
  embedded policy is exporter-controlled; pin real thresholds in a
  `--policy` file the exporter cannot edit, and pin `"waivers": []`
  explicitly (fields absent from the file merge in from the embedded
  policy). Every report names its `policy_source`. Hard floors clamp
  weakening attempts and FAIL (`policy-hard-floor`): waiver duration
  ≤ 90 days, declared-metric tolerance ≤ 0.01, export age ≤ 168h,
  significance sample ≥ 10, segment gate size ≤ 20, regression drop
  tolerance ≤ 0.25, citation-coverage floor ≥ 0.5, slice/metric floors
  above their minima, latency budgets ≤ 60s/120s, cost ≤ $10/query
  ($100k total), non-relevant-citation ≤ 0.9, no-relevant ≤ 0.5,
  duplicate/near-duplicate rates ≤ 0.2/0.3, evidence rates ≥ 0.5, and
  the rest of the table in `docs/protocol.md` — every gate threshold has
  a hard floor, so absurd budgets (1e9 ms / $999) clamp and fail.
  There are no disable toggles: integrity checks cannot be switched off
  by any policy.
- **Waivers are audited and never clean.** A waiver scopes to one rule +
  one typed subject (`subject_type`: query/segment/corpus/index/export/
  metric/baseline/policy; segment-floor subjects carry the metric, e.g.
  `language=he:recall`),   needs a substantive reason (≥ 12 characters, ≥ 3 distinct words,
  ≥ 2 words of ≥ 4 characters, ≥ 8 distinct alphanumeric characters;
  `aaaaaaaaaaaa`, `foo bar baz qux` and `aaa bbb ccc ddd` filler is
  rejected), an approver different from the requester (Unicode-aware
  folding: case/diacritic/separator variants fold, distinct Hebrew
  names stay distinct, first-name-vs-full-name, digit-suffix and
  initial variants — `A. Smith` vs `Alice Smith` — count as the same
  person, while `Alice Smith` vs `Alice Jones` do not), and a strict `YYYY-MM-DD` expiry
  in the future within the
  cap. One waiver waives exactly one finding. Integrity rules (schema,
  duplicate ids, dangling references, leakage, fabricated citations,
  declared-metric mismatch, embedding mismatch, baseline qrels mismatch,
  empty/future export, hard floors, invalid waivers) can never be
  waived. Waived findings stay listed; the verdict is at best
  PASS_WITH_WAIVERS (exit 1). Expired/malformed waivers are failures;
  unused waivers warn.
- **Reports are shareable and fingerprintable.** `--masked` is
  structural and single-pass (linear in report size): it pseudonymizes
  query/chunk/doc/claim/segment/index ids with stable type-scoped
  labels and redacts versions, embedding model/version strings of any
  length (single-character included), environment, baseline label and
  baseline query/chunk ids (embedded or `--baseline`), chunk metadata
  origin/source, hashes, waiver people/reasons/subjects, and every
  exporter free-form token echoed in findings (unknown schema/policy/
  waiver field names, invalid waiver rules), including many-segment
  dotted ids matched whole and repr-escaped forms (a backslash in a
  field name reaches messages escaped) — while known metric
  subjects like `latency_p50_ms` stay readable. It replaces the
  fingerprint with `masked`, and masked mode never echoes unknown
  `--policy` field names to stderr. Query and chunk text are never echoed in
  any report. The canonical fingerprint is an order-insensitive SHA-256
  over the export (`generated_at` and embedded `policy` excluded;
  retrieved order preserved because rank is semantic; waiver order is
  not semantic) plus the effective (clamped) and attempted (pre-clamp)
  policy and, when supplied, the external `--baseline` export, so
  restating a default keeps it but any weakening attempt or baseline
  swap changes it. Metrics carry honest n/N denominators, skipped checks are
  counted by reason, and remediation is ordered failures-first.

## Commands

```bash
python3 scripts/rag_guard.py check export.json [--policy policy.json] \
    [--baseline baseline-export.json] [--now 2026-12-20T12:00:00Z] \
    [--format text|json|md] [--masked]
python3 scripts/rag_guard.py fingerprint export.json [--policy policy.json] [--masked]
python3 scripts/rag_guard.py explain eval-leakage
```

Exit codes: `0` clean PASS · `1` FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS · `2` usage/input error. `--now` defaults to the
current UTC time; pin it in CI/tests for determinism.

## Honest limits

The gate judges the export, not the live system: if the exporter omits
queries, qrels, or claims, the gate can only fail closed on what is
missing (empty/small/missing-evidence findings), not invent the rest.
Relevance grades are taken as given — label quality itself is out of
scope. Leakage detection covers the documented signals (metadata, hash
equality, full query-text containment); paraphrased leakage is not
detectable offline. Near-duplicate detection needs exporter-supplied
`normalized_hash` values. Wilcoxon p-values are a normal approximation
(labeled `p_approx`, with `p_approx_display` bounding underflow); the sign test is exact up to n=1000 and a labeled
normal approximation above. Latency/cost are as
exported; the gate does not measure them.

See `docs/protocol.md` for the export schema, metric definitions, rule
catalog, hard floors and waiver rules; `examples/` for a passing export
and a breaking one; `templates/` for policy/export templates and CI.
