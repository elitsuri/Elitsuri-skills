#!/usr/bin/env python3
"""RAG Retrieval Quality Gate.

Offline, read-only evaluation gate over a normalized JSON export of a
retrieval-augmented generation (RAG) system. Every metric is recomputed
from the raw per-query data (qrels, ranked retrieved lists, citations);
declared aggregates in the export are cross-checked, never trusted.

Stdlib only. No network, no API keys, no file writes.

Exit codes:
  0  PASS (clean: no failures, no warnings, no waived findings)
  1  FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS
  2  usage or input error (malformed JSON, hostile magnitudes, bad policy
     file, naive timestamps, ...) -- always a clean message, no traceback
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

VERSION = "1.1.1"
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_QUERIES = 10_000
MAX_CHUNKS = 20_000
MAX_RETRIEVED_PER_QUERY = 1_000
MAX_RELEVANT_PER_QUERY = 1_000
MAX_CLAIMS_PER_QUERY = 1_000
MAX_CITATIONS_PER_CLAIM = 100
MAX_ID_LEN = 256
MAX_STR_LEN = 10_000
MAX_TEXT_LEN = 50_000
MAX_GRADE = 5
MAX_ABS_INT = 10 ** 15          # hostile-integer cap for every numeric field
MAX_INT_DIGITS = 18             # JSON integers longer than this are input errors
SEGMENT_DIMENSIONS = ("language", "source", "intent")

# --------------------------------------------------------------------------
# Rule catalog: rule -> (default severity, integrity/unwaivable, title,
# remediation). Integrity findings can never be waived.
# --------------------------------------------------------------------------
RULES = {
    "schema-validation": ("fail", True, "Export violates the strict schema",
        "Fix the exporter to emit the documented schema; unknown, mistyped, or null fields are never ignored."),
    "duplicate-id": ("fail", True, "Duplicate identifier in a collection",
        "Make ids unique per collection; duplicates make every downstream metric ambiguous."),
    "dangling-reference": ("fail", True, "Reference to a chunk that is not in the corpus",
        "Export the full corpus chunk list, or remove references to chunks that do not exist."),
    "empty-export": ("fail", True, "Export has no queries or no corpus chunks",
        "Export a real evaluation set; an empty export proves nothing."),
    "stale-export": ("fail", False, "Export is older than the policy age limit",
        "Re-run the evaluation and export fresh results."),
    "future-export": ("fail", True, "Export timestamp is in the future",
        "Fix the exporter clock; future-dated evidence cannot be trusted."),
    "policy-hard-floor": ("fail", True, "Policy attempts to weaken a hard floor",
        "Bring the policy value inside the hard-floor bound; the attempted value was clamped, not applied."),
    "policy-validation": ("fail", True, "Embedded policy is malformed",
        "Fix the embedded policy types/ranges, or pin a valid policy with --policy."),
    "waiver-invalid": ("fail", True, "Waiver is malformed, expired, or not independently approved",
        "Give the waiver an exact rule+subject, a substantive reason, an approver different from the requester, and a future expiry within the cap."),
    "waiver-unused": ("warn", False, "Waiver matches no finding",
        "Remove the stale waiver, or check that its rule and subject still match a real finding."),
    "metric-floor": ("fail", False, "Aggregate retrieval metric below its policy floor",
        "Improve retrieval (chunking, embeddings, reranking, hybrid search) or revisit the floor in the pinned policy."),
    "segment-floor": ("fail", False, "A language/source/intent slice is below its floor",
        "Investigate the failing slice specifically; a strong average must not hide a broken segment."),
    "small-eval-set": ("warn", False, "Evaluation set is too small for confident claims",
        "Grow the labeled eval set; treat current metrics as directional only."),
    "small-segment": ("warn", False, "A segment slice has too few eligible queries to gate",
        "Add labeled queries for this slice so its floor can actually be enforced."),
    "empty-result-rate": ("fail", False, "Too many queries returned no results",
        "Check index coverage, filters, and query preprocessing for the empty queries."),
    "duplicate-content": ("warn", False, "Identical chunk content under multiple chunk ids",
        "Deduplicate the corpus; duplicate chunks waste top-k slots and distort metrics."),
    "near-duplicate-content": ("warn", False, "Near-duplicate chunks (same normalized text)",
        "Merge or canonicalize near-duplicate chunks before indexing."),
    "eval-leakage": ("fail", True, "Evaluation data leaked into the index/corpus",
        "Remove eval queries/gold labels from index metadata and corpus; re-run on a clean index. Metrics from a leaked index are invalid."),
    "fabricated-citation": ("fail", True, "Answer cites a chunk that was not retrieved for that query",
        "Constrain generation to cite only retrieved chunks; treat non-retrieved citations as fabrication."),
    "citation-coverage": ("fail", False, "Too few answer claims cite a retrieved chunk",
        "Require citations per claim in the generation prompt/format, or drop uncited claims."),
    "nonrelevant-citation": ("warn", False, "Many citations point at retrieved but non-relevant chunks",
        "Improve reranking/grounding so citations support the claim, not merely exist."),
    "missing-citation-evidence": ("warn", False, "No answer claims exported, citation grounding unchecked",
        "Export answer claims with their citations so grounding can be gated."),
    "missing-cost-evidence": ("warn", False, "No per-query cost exported, cost budget unchecked",
        "Export cost_usd per query so the cost budget can be gated."),
    "partial-citation-evidence": ("fail", False, "Only a fraction of queries carry answer claims",
        "Export answer claims for (nearly) every query; grounding measured on a sliver of the eval set proves nothing about the rest."),
    "partial-cost-evidence": ("fail", False, "Only a fraction of queries carry cost data",
        "Export cost_usd for (nearly) every query; a mean over a sliver does not gate the cost budget."),
    "partial-latency-evidence": ("fail", False, "Only a fraction of queries carry valid latency data",
        "Export a valid latency_ms for every query; percentiles over a sliver do not gate the latency budget."),
    "corpus-version-mismatch": ("fail", False, "Index was built from a different corpus version",
        "Rebuild the index from the pinned corpus version, or pin the version actually indexed."),
    "stale-index": ("fail", False, "Index predates the corpus update or exceeds the index age limit",
        "Rebuild/refresh the index from the current corpus."),
    "chunk-count-mismatch": ("fail", False, "Declared chunk count does not match the exported chunks",
        "Export the complete chunk list or correct the declared count."),
    "embedding-mismatch": ("fail", True, "Query-side and index-side embedding model/version differ",
        "Embed queries with exactly the model/version used to build the index; mismatched vectors invalidate retrieval."),
    "score-order": ("warn", False, "Retrieved scores are not in non-increasing rank order",
        "Export retrieved chunks in true rank order with their scores."),
    "duplicate-retrieved": ("warn", False, "Same chunk appears more than once in one retrieved list",
        "Deduplicate retrieved results before ranking; repeats waste top-k slots."),
    "rank-mismatch": ("warn", False, "Declared rank does not match list position",
        "Export rank as the 1-based list position, or omit it."),
    "no-relevant-query": ("warn", False, "Many queries have no relevant chunks in the qrels",
        "Label relevant chunks for these queries or remove them; they cannot measure recall."),
    "latency-budget": ("fail", False, "Latency percentile above its policy budget",
        "Profile retrieval/reranking latency, or revisit the budget in the pinned policy."),
    "cost-budget": ("fail", False, "Cost per query above its policy budget",
        "Reduce per-query cost (smaller reranker, caching, fewer candidates) or revisit the budget."),
    "declared-metric-mismatch": ("fail", True, "Declared aggregate does not match recomputation from raw data",
        "Fix the exporter's metric computation; declared aggregates are cross-checked, never trusted."),
    "regression-drop": ("fail", False, "Candidate regressed versus baseline beyond tolerance",
        "Investigate the per-query losses versus baseline before shipping the candidate."),
    "regression-small-sample": ("warn", False, "Too few paired queries for a significance claim",
        "Do not claim statistical significance; grow the paired eval set."),
    "unpaired-baseline-query": ("warn", False, "Query present on only one side of the baseline comparison",
        "Run baseline and candidate on the identical query set."),
    "baseline-qrels-mismatch": ("fail", True, "Baseline qrels differ from candidate qrels for a query",
        "Use identical relevance judgments for baseline and candidate; otherwise the comparison is meaningless."),
    "ambiguous-baseline": ("fail", True, "Both an embedded baseline and --baseline were supplied",
        "Supply exactly one baseline."),
}

INTEGRITY_RULES = {r for r, (_, integ, _, _) in RULES.items() if integ}

# --------------------------------------------------------------------------
# Policy
# --------------------------------------------------------------------------
DEFAULT_POLICY = {
    "primary_k": 5,
    "k_values": [1, 3, 5, 10],
    "min_recall_at_primary": 0.7,
    "min_precision_at_primary": 0.2,
    "min_hit_rate_at_primary": 0.8,
    "min_mrr": 0.5,
    "min_map": 0.4,
    "min_ndcg_at_primary": 0.6,
    "segment_min_recall": 0.5,
    "segment_min_ndcg": 0.4,
    "segment_min_queries": 3,
    "max_empty_result_rate": 0.05,
    "min_citation_coverage": 0.9,
    "max_nonrelevant_citation_rate": 0.5,
    "max_latency_p50_ms": 2000,
    "max_latency_p95_ms": 5000,
    "max_cost_per_query_usd": 0.05,
    "max_total_cost_usd": None,
    "max_duplicate_content_rate": 0.02,
    "max_near_duplicate_rate": 0.05,
    "max_no_relevant_rate": 0.2,
    "min_claim_evidence_rate": 0.9,
    "min_cost_evidence_rate": 0.9,
    "min_latency_evidence_rate": 1.0,
    "max_recall_drop": 0.02,
    "max_ndcg_drop": 0.02,
    "max_mrr_drop": 0.02,
    "min_paired_queries_for_significance": 20,
    "significance_alpha": 0.05,
    "declared_metric_tolerance": 0.001,
    "max_export_age_hours": 72,
    "future_tolerance_minutes": 5,
    "max_index_age_hours": None,
    "waiver_max_days": 90,
    "small_sample_warn_below": 30,
    "waivers": [],
}

# Hard floors: (bound, direction). direction "max": value must be <= bound;
# "min": value must be >= bound. Attempts beyond the bound are clamped and
# reported as policy-hard-floor failures. The export cannot weaken these.
HARD_FLOORS = {
    "waiver_max_days": (90, "max"),
    "declared_metric_tolerance": (0.01, "max"),
    "max_export_age_hours": (168, "max"),
    "future_tolerance_minutes": (60, "max"),
    "min_paired_queries_for_significance": (10, "min"),
    "small_sample_warn_below": (10, "min"),
    "segment_min_queries": (20, "max"),
    "max_recall_drop": (0.25, "max"),
    "max_ndcg_drop": (0.25, "max"),
    "max_mrr_drop": (0.25, "max"),
    "min_citation_coverage": (0.5, "min"),
    "segment_min_recall": (0.3, "min"),
    "segment_min_ndcg": (0.2, "min"),
    "min_recall_at_primary": (0.2, "min"),
    "min_ndcg_at_primary": (0.2, "min"),
    "min_mrr": (0.1, "min"),
    "min_map": (0.1, "min"),
    "min_hit_rate_at_primary": (0.2, "min"),
    "max_empty_result_rate": (0.5, "max"),
    "significance_alpha": (0.1, "max"),
    "min_precision_at_primary": (0.05, "min"),
    "max_latency_p50_ms": (60_000, "max"),
    "max_latency_p95_ms": (120_000, "max"),
    "max_cost_per_query_usd": (10, "max"),
    "max_total_cost_usd": (100_000, "max"),
    "max_index_age_hours": (8_760, "max"),
    "max_nonrelevant_citation_rate": (0.9, "max"),
    "max_no_relevant_rate": (0.5, "max"),
    "max_duplicate_content_rate": (0.2, "max"),
    "max_near_duplicate_rate": (0.3, "max"),
    "min_claim_evidence_rate": (0.5, "min"),
    "min_cost_evidence_rate": (0.5, "min"),
    "min_latency_evidence_rate": (0.5, "min"),
}

# Policy field kinds: int, number, rate (0..1), nullable_number, klist, waivers
POLICY_KINDS = {
    "primary_k": "int", "k_values": "klist",
    "min_recall_at_primary": "rate", "min_precision_at_primary": "rate",
    "min_hit_rate_at_primary": "rate", "min_mrr": "rate", "min_map": "rate",
    "min_ndcg_at_primary": "rate", "segment_min_recall": "rate",
    "segment_min_ndcg": "rate", "segment_min_queries": "int",
    "max_empty_result_rate": "rate", "min_citation_coverage": "rate",
    "max_nonrelevant_citation_rate": "rate",
    "max_latency_p50_ms": "number", "max_latency_p95_ms": "number",
    "max_cost_per_query_usd": "number", "max_total_cost_usd": "nullable_number",
    "max_duplicate_content_rate": "rate", "max_near_duplicate_rate": "rate",
    "max_no_relevant_rate": "rate", "min_claim_evidence_rate": "rate",
    "min_cost_evidence_rate": "rate", "min_latency_evidence_rate": "rate",
    "max_recall_drop": "rate",
    "max_ndcg_drop": "rate", "max_mrr_drop": "rate",
    "min_paired_queries_for_significance": "int",
    "significance_alpha": "rate", "declared_metric_tolerance": "rate",
    "max_export_age_hours": "number", "future_tolerance_minutes": "number",
    "max_index_age_hours": "nullable_number", "waiver_max_days": "int",
    "small_sample_warn_below": "int", "waivers": "waivers",
}

WAIVER_FIELDS = {"rule", "subject_type", "subject_id", "reason",
                 "requested_by", "approved_by", "expires_on"}
SUBJECT_TYPES = {"query", "segment", "corpus", "index", "export", "metric",
                 "baseline", "policy"}


class InputError(Exception):
    """Clean usage/input error -> exit 2."""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
def is_int(v):
    # Magnitude-capped: a hostile 10**400 must be a clean schema/input
    # error everywhere, never an OverflowError from float conversion or
    # a ValueError from int->str formatting.
    return (isinstance(v, int) and not isinstance(v, bool)
            and abs(v) <= MAX_ABS_INT)


def is_num(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return abs(v) <= MAX_ABS_INT
    return isinstance(v, float) and math.isfinite(v)


def parse_timestamp(value):
    """Parse an ISO-8601 timestamp; require a UTC offset. None if invalid."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_text(text):
    """Normalize for leakage containment: NFKC + casefold, every
    punctuation/symbol character becomes a space, whitespace collapses.
    'password please?' and 'password please ?' normalize identically, so
    spacing before punctuation cannot evade containment."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    spaced = "".join(c if (c.isalnum() or c.isspace()) else " "
                     for c in folded)
    return re.sub(r"\s+", " ", spaced).strip()


def is_corpus_origin(origin):
    """Chunk metadata origin 'corpus' is matched case-insensitively
    (and ignoring surrounding whitespace): 'Corpus' is not leakage."""
    return isinstance(origin, str) \
        and origin.strip().casefold() == "corpus"


def fold_person(name):
    """Fold a person name for approver!=requester comparison.

    Unicode-aware: NFKD + strip combining marks (diacritics/niqqud) +
    casefold, keeping letters/digits of ANY script. Distinct Hebrew
    names fold to distinct non-empty strings; 'álice' still folds to
    'alice'."""
    decomposed = unicodedata.normalize("NFKD", name)
    stripped = "".join(c for c in decomposed
                       if unicodedata.category(c) != "Mn")
    return "".join(c for c in stripped.casefold() if c.isalnum())


def person_tokens(name):
    decomposed = unicodedata.normalize("NFKD", name)
    stripped = "".join(c for c in decomposed
                       if unicodedata.category(c) != "Mn")
    return [t for t in re.split(r"[^\w]+", stripped.casefold(), flags=re.UNICODE)
            if t and any(c.isalnum() for c in t)]


def _token_matches(x, y):
    """Name tokens match when equal, or one is a single-letter initial
    of the other ('a' ~ 'alice', Hebrew initial likewise)."""
    return x == y or (len(x) == 1 and y.startswith(x)) \
        or (len(y) == 1 and x.startswith(y))


def same_person(a, b):
    """Conservative identity check for waiver independence: equal folds,
    folds equal after stripping trailing digits ('alice1' ~ 'alice'),
    one name's token set contained in the other's ('alice' ~
    'alice smith', Hebrew first name ~ full name), or initial-token
    folding ('a. smith' ~ 'alice smith', 'alice s.' ~ 'alice smith')
    all count as the same person. Distinct full names sharing a first
    name ('alice smith' vs 'alice jones', 'a. jones' vs 'alice smith')
    do not."""
    fa, fb = fold_person(a), fold_person(b)
    if not fa or not fb:
        return True  # unidentifiable approver/requester: fail closed
    if fa == fb:
        return True
    stripped_a = fa.rstrip("0123456789")
    if stripped_a and stripped_a == fb.rstrip("0123456789"):
        return True
    la, lb = person_tokens(a), person_tokens(b)
    ta, tb = set(la), set(lb)
    if ta and tb and (ta <= tb or tb <= ta):
        return True
    if not la or not lb:
        return True
    # Initial folding, same token count: every pair matches, with a
    # single-letter token matching a name that starts with it.
    if len(la) == len(lb) and all(_token_matches(x, y)
                                  for x, y in zip(la, lb)):
        return True
    # Initial folding with extra tokens (e.g. a middle initial on one
    # side): the shorter name's tokens match a subsequence of the
    # longer, anchored by at least one full (non-initial) token so a
    # lone initial never identifies anyone.
    short, long_ = (la, lb) if len(la) < len(lb) else (lb, la)
    if len(short) >= 2:
        pos = 0
        anchored = False
        for token in short:
            while pos < len(long_) and not _token_matches(token, long_[pos]):
                pos += 1
            if pos >= len(long_):
                return False
            if len(token) > 1 and len(long_[pos]) > 1:
                anchored = True
            pos += 1
        return anchored
    return False


# Words that are filler, not a reason. A reason whose distinct words
# are mostly filler ('foo bar baz qux', 'lorem ipsum dolor') fails;
# one such word inside a real reason ('test corpus rebuild scheduled')
# does not.
FILLER_WORDS = {
    "foo", "bar", "baz", "qux", "quux", "lorem", "ipsum", "dolor",
    "amet", "asdf", "qwerty", "xxxx", "yyyy", "zzzz", "xxx", "yyy",
    "zzz", "tbd", "todo", "placeholder", "example", "sample",
    "testing", "test", "abc", "def", "ghi", "jkl", "mno", "pqr",
    "stu", "vwx", "abcd", "efgh", "ijkl", "mnop", "qrst", "uvwx",
}


def _is_sequential_run(word):
    """'abcd' / 'wxyz': consecutive code points, a keyboard filler."""
    return len(word) >= 3 and all(
        ord(word[i + 1]) - ord(word[i]) == 1
        for i in range(len(word) - 1))


def substantive_reason(reason):
    """A waiver reason must be real words, not filler: >= 12 chars,
    >= 3 distinct words of >= 2 chars, at least two words of >= 4
    chars, >= 8 distinct alphanumeric characters, and no
    repeated-pattern filler (majority repeated-character words like
    'aaa bbb ccc ddd', majority filler/sequential words like
    'foo bar baz qux'). 'aaaaaaaaaaaa' and repeated single words are
    rejected."""
    if not isinstance(reason, str) or len(reason.strip()) < 12:
        return False
    words = [w for w in re.split(r"[^\w]+", reason.casefold(),
                                 flags=re.UNICODE) if len(w) >= 2]
    distinct = set(words)
    if len(distinct) < 3:
        return False
    if sum(1 for w in distinct if len(w) >= 4) < 2:
        return False
    if len({c for c in reason.casefold() if c.isalnum()}) < 8:
        return False
    repeated_char = sum(1 for w in distinct if len(set(w)) == 1)
    if repeated_char * 2 >= len(distinct):
        return False
    filler = sum(1 for w in distinct
                 if w in FILLER_WORDS or _is_sequential_run(w))
    if filler * 2 > len(distinct):
        return False
    return True


def percentile_nearest_rank(sorted_values, pct):
    if not sorted_values:
        return None
    rank = max(1, math.ceil(pct / 100.0 * len(sorted_values)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


def mean(values):
    return sum(values) / len(values) if values else None


# --------------------------------------------------------------------------
# Pure metric math (hand-verifiable; retrieved order is rank order)
# --------------------------------------------------------------------------
def _hits(retrieved_ids, relevant, k):
    """Relevant chunk ids in top-k; a repeated chunk only hits once."""
    seen = set()
    hits = []
    for cid in retrieved_ids[:k]:
        if cid in seen:
            continue
        seen.add(cid)
        if relevant.get(cid, 0) >= 1:
            hits.append(cid)
    return hits


def recall_at_k(retrieved_ids, relevant, k):
    total = sum(1 for g in relevant.values() if g >= 1)
    if total == 0:
        return None
    return len(_hits(retrieved_ids, relevant, k)) / total


def precision_at_k(retrieved_ids, relevant, k):
    """Hits / k (denominator is k even when fewer were returned)."""
    if k <= 0:
        return None
    return len(_hits(retrieved_ids, relevant, k)) / k


def precision_at_returned(retrieved_ids, relevant, k):
    denom = min(k, len(retrieved_ids))
    if denom == 0:
        return None
    return len(_hits(retrieved_ids, relevant, k)) / denom


def hit_at_k(retrieved_ids, relevant, k):
    total = sum(1 for g in relevant.values() if g >= 1)
    if total == 0:
        return None
    return 1.0 if _hits(retrieved_ids, relevant, k) else 0.0


def reciprocal_rank(retrieved_ids, relevant):
    seen = set()
    for i, cid in enumerate(retrieved_ids, start=1):
        if cid in seen:
            continue
        seen.add(cid)
        if relevant.get(cid, 0) >= 1:
            return 1.0 / i
    return 0.0


def average_precision(retrieved_ids, relevant):
    total = sum(1 for g in relevant.values() if g >= 1)
    if total == 0:
        return None
    seen = set()
    hits = 0
    total_prec = 0.0
    for i, cid in enumerate(retrieved_ids, start=1):
        if cid in seen:
            continue
        seen.add(cid)
        if relevant.get(cid, 0) >= 1:
            hits += 1
            total_prec += hits / i
    return total_prec / total


def dcg_at_k(retrieved_ids, relevant, k):
    seen = set()
    total = 0.0
    for i, cid in enumerate(retrieved_ids[:k], start=1):
        if cid in seen:
            continue
        seen.add(cid)
        grade = relevant.get(cid, 0)
        if grade > 0:
            total += (2 ** grade - 1) / math.log2(i + 1)
    return total


def ideal_dcg_at_k(relevant, k):
    grades = sorted((g for g in relevant.values() if g > 0), reverse=True)
    return sum((2 ** g - 1) / math.log2(i + 1)
               for i, g in enumerate(grades[:k], start=1))


def ndcg_at_k(retrieved_ids, relevant, k):
    ideal = ideal_dcg_at_k(relevant, k)
    if ideal == 0:
        return None
    return dcg_at_k(retrieved_ids, relevant, k) / ideal


SIGN_TEST_EXACT_MAX_N = 1000


def sign_test(wins, losses):
    """Two-sided sign test under p=0.5. Returns (p, method, p_display).

    Exact binomial for n <= 1000. Above that, a continuity-corrected
    normal approximation (exact summation over thousands of huge
    binomial coefficients takes seconds-to-minutes). When the true p
    underflows a double (e.g. 10000 wins, 0 losses: p = 2/2**10000),
    p_display reports a bound ('<1e-300') instead of a fake exact 0."""
    n = wins + losses
    if n == 0:
        return None, None, None
    if n <= SIGN_TEST_EXACT_MAX_N:
        def cdf_le(x):
            return sum(math.comb(n, i) for i in range(0, x + 1)) / (2 ** n)
        def cdf_ge(x):
            return sum(math.comb(n, i) for i in range(x, n + 1)) / (2 ** n)
        p = min(1.0, 2.0 * min(cdf_le(wins), cdf_ge(wins)))
        method = "exact"
    else:
        z = (abs(wins - n / 2.0) - 0.5) / math.sqrt(n / 4.0)
        p = math.erfc(z / math.sqrt(2.0)) if z > 0 else 1.0
        p = min(1.0, p)
        method = "normal_approx"
    if p == 0.0:
        return p, method, "<1e-300"
    return p, method, f"{p:.6g}"


def sign_test_p(wins, losses):
    """Two-sided sign-test p-value (exact for n<=1000, else normal approx)."""
    return sign_test(wins, losses)[0]


def wilcoxon_signed_rank(deltas):
    """Wilcoxon signed-rank with tie-averaged ranks and a normal
    approximation (tie + continuity corrected). Returns dict or None.
    p_approx is computed via erfc so the far tail stays accurate;
    when it still underflows a double, p_approx_display reports a
    bound ('<1e-300') instead of a fake exact 0, like the sign test."""
    nonzero = [d for d in deltas if d != 0]
    n = len(nonzero)
    if n == 0:
        return None
    order = sorted(range(n), key=lambda i: abs(nonzero[i]))
    ranks = [0.0] * n
    tie_sizes = []
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(nonzero[order[j + 1]]) == abs(nonzero[order[i]]):
            j += 1
        avg_rank = (i + 1 + j + 1) / 2.0
        for t in range(i, j + 1):
            ranks[order[t]] = avg_rank
        if j > i:
            tie_sizes.append(j - i + 1)
        i = j + 1
    w_plus = sum(r for r, d in zip(ranks, nonzero) if d > 0)
    w_minus = sum(r for r, d in zip(ranks, nonzero) if d < 0)
    w = min(w_plus, w_minus)
    mu = n * (n + 1) / 4.0
    var = n * (n + 1) * (2 * n + 1) / 24.0
    var -= sum(t ** 3 - t for t in tie_sizes) / 48.0
    if var <= 0:
        return {"n_nonzero": n, "w_plus": w_plus, "w_minus": w_minus,
                "w": w, "z": None, "p_approx": None,
                "p_approx_display": None}
    z = (w - mu + 0.5) / math.sqrt(var) if w < mu else (w - mu - 0.5) / math.sqrt(var)
    p = min(1.0, max(0.0, math.erfc(abs(z) / math.sqrt(2.0))))
    return {"n_nonzero": n, "w_plus": w_plus, "w_minus": w_minus,
            "w": w, "z": z, "p_approx": p,
            "p_approx_display": "<1e-300" if p == 0.0 else f"{p:.6g}"}


# --------------------------------------------------------------------------
# Findings
# --------------------------------------------------------------------------
class Findings:
    def __init__(self):
        self.items = []
        self.checks_run = 0
        self.skipped = Counter()

    def add(self, rule, subject_type, subject_id, message, severity=None,
            evidence=None):
        default_sev = RULES[rule][0]
        self.items.append({
            "rule": rule,
            "severity": severity or default_sev,
            "integrity": rule in INTEGRITY_RULES,
            "subject_type": subject_type,
            "subject_id": str(subject_id),
            "message": message,
            "evidence": evidence or {},
            "waived": False,
        })

    def schema(self, subject_type, subject_id, message, evidence=None):
        self.add("schema-validation", subject_type, subject_id, message,
                 evidence=evidence)


def check_unknown(findings, obj, allowed, subject_type, subject_id, where):
    for key in sorted(set(obj) - allowed):
        findings.schema(subject_type, subject_id,
                        f"unknown field {key!r} in {where}",
                        {"field": key, "where": where})


def valid_id(findings, value, subject_type, subject_id, where):
    if not isinstance(value, str) or not value or len(value) > MAX_ID_LEN:
        findings.schema(subject_type, subject_id,
                        f"{where} must be a non-empty string id (<= {MAX_ID_LEN} chars)",
                        {"where": where})
        return None
    return value


def opt_str(findings, obj, key, subject_type, subject_id, where,
            max_len=MAX_STR_LEN):
    """Optional nullable string field; returns value or None."""
    if key not in obj or obj[key] is None:
        return None
    v = obj[key]
    if not isinstance(v, str) or len(v) > max_len:
        findings.schema(subject_type, subject_id,
                        f"{where}.{key} must be a string (<= {max_len} chars) or null",
                        {"field": key, "where": where})
        return None
    return v


def req_str(findings, obj, key, subject_type, subject_id, where):
    v = obj.get(key)
    if not isinstance(v, str) or not v or len(v) > MAX_STR_LEN:
        findings.schema(subject_type, subject_id,
                        f"{where}.{key} is required and must be a non-empty string",
                        {"field": key, "where": where})
        return None
    return v


# --------------------------------------------------------------------------
# Policy resolution: defaults <- embedded <- --policy file, then hard floors
# --------------------------------------------------------------------------
def validate_policy_dict(raw, source, redact_unknown_fields=False):
    """Return (clean_dict, errors). source: 'embedded' or 'file'.
    With redact_unknown_fields (masked mode), unknown field names are
    never echoed in the error text that reaches stderr; the name still
    travels in the evidence slot for masked-report redaction."""
    clean, errors = {}, []
    if not isinstance(raw, dict):
        return {}, [(f"{source} policy must be a JSON object", None)]
    for key in sorted(set(raw) - set(DEFAULT_POLICY)):
        shown = "<redacted-value>" if redact_unknown_fields else repr(key)
        errors.append((f"unknown policy field {shown} in {source} policy", key))
    for key, value in raw.items():
        if key not in DEFAULT_POLICY:
            continue
        kind = POLICY_KINDS[key]
        ok = True
        if kind == "int":
            ok = is_int(value) and 0 <= value <= 100_000
        elif kind == "number":
            ok = is_num(value) and 0 <= value <= 1e9
        elif kind == "nullable_number":
            ok = value is None or (is_num(value) and 0 <= value <= 1e12)
        elif kind == "rate":
            ok = is_num(value) and 0 <= value <= 1
        elif kind == "klist":
            ok = (isinstance(value, list) and 1 <= len(value) <= 20
                  and all(is_int(v) and 1 <= v <= 100 for v in value))
        elif kind == "waivers":
            ok = isinstance(value, list) and len(value) <= 1000
        if not ok:
            errors.append((
                f"policy field {key!r} in {source} policy has an invalid "
                f"value for kind {kind}", key))
        else:
            clean[key] = value
    return clean, errors


def resolve_policy(embedded_raw, file_raw, findings,
                   redact_unknown_fields=False):
    """Merge policy layers, clamp hard floors. Returns (effective, attempted,
    source). A malformed --policy file is an InputError; a malformed embedded
    policy is a finding and its bad fields are ignored. In masked mode
    (redact_unknown_fields) the InputError never echoes unknown
    --policy field names to stderr."""
    attempted = dict(DEFAULT_POLICY)
    attempted["k_values"] = list(DEFAULT_POLICY["k_values"])
    attempted["waivers"] = []
    source = "default"
    if embedded_raw is not None:
        clean, errors = validate_policy_dict(embedded_raw, "embedded")
        for err, field in errors:
            findings.add("policy-validation", "policy", "embedded", err,
                         evidence={"field": field} if field else {})
        attempted.update(clean)
        source = "embedded"
    if file_raw is not None:
        clean, errors = validate_policy_dict(
            file_raw, "file",
            redact_unknown_fields=redact_unknown_fields)
        if errors:
            raise InputError("; ".join(err for err, _ in errors))
        attempted.update(clean)
        source = "file" if embedded_raw is None else "file+embedded"
    effective = dict(attempted)
    effective["k_values"] = sorted(set(attempted["k_values"]))
    if effective["primary_k"] not in effective["k_values"]:
        effective["k_values"] = sorted(effective["k_values"]
                                       + [effective["primary_k"]])
    if not (1 <= effective["primary_k"] <= 100):
        findings.add("policy-hard-floor", "policy", "primary_k",
                     "primary_k must be within 1..100; clamped",
                     evidence={"attempted": effective["primary_k"]})
        effective["primary_k"] = min(100, max(1, effective["primary_k"]))
    for field, (bound, direction) in sorted(HARD_FLOORS.items()):
        value = effective[field]
        if value is None:
            continue
        if direction == "max" and value > bound:
            findings.add(
                "policy-hard-floor", "policy", field,
                f"policy {field}={value} weakens the hard floor (max {bound}); clamped to {bound}",
                evidence={"field": field, "attempted": value, "bound": bound})
            effective[field] = bound
        elif direction == "min" and value < bound:
            findings.add(
                "policy-hard-floor", "policy", field,
                f"policy {field}={value} weakens the hard floor (min {bound}); clamped to {bound}",
                evidence={"field": field, "attempted": value, "bound": bound})
            effective[field] = bound
    return effective, attempted, source


# --------------------------------------------------------------------------
# Export schema validation + normalization
# --------------------------------------------------------------------------
TOP_FIELDS = {"generated_at", "environment", "index", "corpus",
              "query_embedding", "queries", "baseline", "declared_metrics",
              "policy"}
INDEX_FIELDS = {"index_id", "corpus_version", "embedding_model",
                "embedding_version", "built_at", "chunk_count"}
CORPUS_FIELDS = {"version", "updated_at", "chunk_count", "chunks"}
CHUNK_FIELDS = {"chunk_id", "doc_id", "content_hash", "normalized_hash",
                "source", "text", "metadata"}
CHUNK_METADATA_FIELDS = {"origin", "contains_query_ids", "gold_for_query_ids"}
EMBEDDING_FIELDS = {"model", "version"}
QUERY_FIELDS = {"query_id", "text", "text_hash", "language", "source",
                "intent", "embedding_model", "embedding_version",
                "relevant", "retrieved", "answer", "latency_ms", "cost_usd"}
RELEVANT_FIELDS = {"chunk_id", "grade"}
RETRIEVED_FIELDS = {"chunk_id", "score", "rank"}
ANSWER_FIELDS = {"claims"}
CLAIM_FIELDS = {"claim_id", "citations"}
BASELINE_FIELDS = {"label", "results"}
BASELINE_RESULT_FIELDS = {"query_id", "retrieved", "relevant"}
DECLARED_FIELDS = {"recall_at_k", "precision_at_k", "hit_rate_at_k",
                   "ndcg_at_k", "mrr", "map", "empty_result_rate",
                   "citation_coverage"}


def _id_list(findings, value, subject_type, subject_id, where, cap):
    if not isinstance(value, list) or len(value) > cap:
        findings.schema(subject_type, subject_id,
                        f"{where} must be a list of at most {cap} ids",
                        {"where": where})
        return []
    out = []
    for v in value:
        cid = valid_id(findings, v, subject_type, subject_id, where)
        if cid is not None:
            out.append(cid)
    return out


def normalize_export(raw, findings):
    """Validate the export strictly; return a normalized structure.
    Best-effort: invalid pieces are dropped after a schema finding, so the
    rest of the gate still runs and reports everything wrong at once."""
    if not isinstance(raw, dict):
        raise InputError("export top level must be a JSON object")
    check_unknown(findings, raw, TOP_FIELDS, "export", "export", "export")

    generated_at = parse_timestamp(raw.get("generated_at"))
    if generated_at is None:
        raise InputError(
            "generated_at is required and must be ISO-8601 with a UTC offset")
    environment = req_str(findings, raw, "environment", "export", "export",
                          "export") or "unknown"

    # --- index ---
    index_raw = raw.get("index")
    index = {"index_id": "index", "corpus_version": None,
             "embedding_model": None, "embedding_version": None,
             "built_at": None, "chunk_count": None}
    if not isinstance(index_raw, dict):
        findings.schema("index", "index", "index is required and must be an object")
    else:
        check_unknown(findings, index_raw, INDEX_FIELDS, "index", "index", "index")
        index["index_id"] = valid_id(findings, index_raw.get("index_id"),
                                     "index", "index", "index.index_id") or "index"
        sid = index["index_id"]
        index["corpus_version"] = req_str(findings, index_raw, "corpus_version",
                                          "index", sid, "index")
        index["embedding_model"] = req_str(findings, index_raw, "embedding_model",
                                           "index", sid, "index")
        index["embedding_version"] = req_str(findings, index_raw,
                                             "embedding_version", "index", sid, "index")
        built = opt_str(findings, index_raw, "built_at", "index", sid, "index", 64)
        if built is not None:
            index["built_at"] = parse_timestamp(built)
            if index["built_at"] is None:
                findings.schema("index", sid,
                                "index.built_at must be ISO-8601 with a UTC offset or null")
        cc = index_raw.get("chunk_count")
        if cc is not None:
            if is_int(cc) and 0 <= cc <= MAX_CHUNKS * 10:
                index["chunk_count"] = cc
            else:
                findings.schema("index", sid,
                                "index.chunk_count must be a non-negative integer or null")

    # --- query embedding ---
    qemb_raw = raw.get("query_embedding")
    query_embedding = {"model": None, "version": None}
    if not isinstance(qemb_raw, dict):
        findings.schema("export", "export",
                        "query_embedding is required and must be an object")
    else:
        check_unknown(findings, qemb_raw, EMBEDDING_FIELDS, "export", "export",
                      "query_embedding")
        query_embedding["model"] = req_str(findings, qemb_raw, "model",
                                           "export", "export", "query_embedding")
        query_embedding["version"] = req_str(findings, qemb_raw, "version",
                                             "export", "export", "query_embedding")

    # --- corpus ---
    corpus_raw = raw.get("corpus")
    corpus = {"version": None, "updated_at": None, "chunk_count": None,
              "chunks": []}
    if not isinstance(corpus_raw, dict):
        findings.schema("corpus", "corpus", "corpus is required and must be an object")
    else:
        check_unknown(findings, corpus_raw, CORPUS_FIELDS, "corpus", "corpus",
                      "corpus")
        corpus["version"] = req_str(findings, corpus_raw, "version", "corpus",
                                    "corpus", "corpus")
        upd = opt_str(findings, corpus_raw, "updated_at", "corpus", "corpus",
                      "corpus", 64)
        if upd is not None:
            corpus["updated_at"] = parse_timestamp(upd)
            if corpus["updated_at"] is None:
                findings.schema("corpus", "corpus",
                                "corpus.updated_at must be ISO-8601 with a UTC offset or null")
        cc = corpus_raw.get("chunk_count")
        if cc is not None:
            if is_int(cc) and 0 <= cc <= MAX_CHUNKS * 10:
                corpus["chunk_count"] = cc
            else:
                findings.schema("corpus", "corpus",
                                "corpus.chunk_count must be a non-negative integer or null")
        chunks_raw = corpus_raw.get("chunks")
        if not isinstance(chunks_raw, list):
            findings.schema("corpus", "corpus", "corpus.chunks is required and must be a list")
            chunks_raw = []
        if len(chunks_raw) > MAX_CHUNKS:
            raise InputError(f"corpus.chunks exceeds the {MAX_CHUNKS} plausibility cap")
        seen_chunk_ids = Counter()
        for entry in chunks_raw:
            if not isinstance(entry, dict):
                findings.schema("corpus", "corpus", "each chunk must be an object")
                continue
            cid = valid_id(findings, entry.get("chunk_id"), "corpus", "corpus",
                           "chunk.chunk_id")
            if cid is None:
                continue
            seen_chunk_ids[cid] += 1
            if seen_chunk_ids[cid] > 1:
                findings.add("duplicate-id", "corpus", cid,
                             f"chunk_id {cid} appears more than once in the corpus; keeping the first copy")
                continue
            check_unknown(findings, entry, CHUNK_FIELDS, "corpus", cid, "chunk")
            meta_raw = entry.get("metadata")
            metadata = {"origin": None, "contains_query_ids": [],
                        "gold_for_query_ids": []}
            if meta_raw is not None:
                if not isinstance(meta_raw, dict):
                    findings.schema("corpus", cid, "chunk.metadata must be an object or null")
                else:
                    check_unknown(findings, meta_raw, CHUNK_METADATA_FIELDS,
                                  "corpus", cid, "chunk.metadata")
                    metadata["origin"] = opt_str(findings, meta_raw, "origin",
                                                 "corpus", cid, "chunk.metadata")
                    if "contains_query_ids" in meta_raw:
                        metadata["contains_query_ids"] = _id_list(
                            findings, meta_raw["contains_query_ids"], "corpus",
                            cid, "chunk.metadata.contains_query_ids", 1000)
                    if "gold_for_query_ids" in meta_raw:
                        metadata["gold_for_query_ids"] = _id_list(
                            findings, meta_raw["gold_for_query_ids"], "corpus",
                            cid, "chunk.metadata.gold_for_query_ids", 1000)
            corpus["chunks"].append({
                "chunk_id": cid,
                "doc_id": valid_id(findings, entry.get("doc_id"), "corpus", cid,
                                   "chunk.doc_id"),
                "content_hash": req_str(findings, entry, "content_hash",
                                        "corpus", cid, "chunk"),
                "normalized_hash": opt_str(findings, entry, "normalized_hash",
                                           "corpus", cid, "chunk"),
                "source": opt_str(findings, entry, "source", "corpus", cid, "chunk"),
                "text": opt_str(findings, entry, "text", "corpus", cid, "chunk",
                                MAX_TEXT_LEN),
                "metadata": metadata,
            })

    # --- queries ---
    queries_raw = raw.get("queries")
    if not isinstance(queries_raw, list):
        findings.schema("export", "export", "queries is required and must be a list")
        queries_raw = []
    if len(queries_raw) > MAX_QUERIES:
        raise InputError(f"queries exceeds the {MAX_QUERIES} plausibility cap")
    queries = []
    seen_query_ids = Counter()
    for entry in queries_raw:
        if not isinstance(entry, dict):
            findings.schema("export", "export", "each query must be an object")
            continue
        qid = valid_id(findings, entry.get("query_id"), "export", "export",
                       "query.query_id")
        if qid is None:
            continue
        seen_query_ids[qid] += 1
        if seen_query_ids[qid] > 1:
            findings.add("duplicate-id", "query", qid,
                         f"query_id {qid} appears more than once; keeping the first copy")
            continue
        check_unknown(findings, entry, QUERY_FIELDS, "query", qid, "query")
        q = {"query_id": qid}
        q["text"] = opt_str(findings, entry, "text", "query", qid, "query",
                            MAX_TEXT_LEN)
        q["text_hash"] = opt_str(findings, entry, "text_hash", "query", qid, "query")
        for dim in SEGMENT_DIMENSIONS:
            raw_dim = req_str(findings, entry, dim, "query", qid, "query")
            # Segment values are case/whitespace-normalized so 'He' and
            # 'he' are the same slice, never two half-sized slices.
            q[dim] = raw_dim.strip().casefold() if raw_dim else "unknown"
        q["embedding_model"] = opt_str(findings, entry, "embedding_model",
                                       "query", qid, "query")
        q["embedding_version"] = opt_str(findings, entry, "embedding_version",
                                         "query", qid, "query")
        # relevant (qrels)
        relevant = {}
        rel_raw = entry.get("relevant")
        if not isinstance(rel_raw, list):
            findings.schema("query", qid, "query.relevant is required and must be a list")
            rel_raw = []
        if len(rel_raw) > MAX_RELEVANT_PER_QUERY:
            raise InputError(f"query {qid} relevant exceeds the plausibility cap")
        for rel in rel_raw:
            if not isinstance(rel, dict):
                findings.schema("query", qid, "each relevant entry must be an object")
                continue
            check_unknown(findings, rel, RELEVANT_FIELDS, "query", qid, "relevant")
            cid = valid_id(findings, rel.get("chunk_id"), "query", qid,
                           "relevant.chunk_id")
            grade = rel.get("grade")
            if cid is None:
                continue
            if not is_int(grade) or not (0 <= grade <= MAX_GRADE):
                findings.schema("query", qid,
                                f"relevant grade for chunk {cid} must be an integer 0..{MAX_GRADE}")
                continue
            if cid in relevant:
                findings.add("duplicate-id", "query", qid,
                             f"chunk {cid} appears twice in the qrels of query {qid}; keeping the first grade")
                continue
            relevant[cid] = grade
        q["relevant"] = relevant
        # retrieved (rank order)
        retrieved = []
        ret_raw = entry.get("retrieved")
        if not isinstance(ret_raw, list):
            findings.schema("query", qid, "query.retrieved is required and must be a list")
            ret_raw = []
        if len(ret_raw) > MAX_RETRIEVED_PER_QUERY:
            raise InputError(f"query {qid} retrieved exceeds the plausibility cap")
        for pos, ret in enumerate(ret_raw, start=1):
            if isinstance(ret, str):  # bare chunk id shorthand
                cid = valid_id(findings, ret, "query", qid, "retrieved")
                if cid is not None:
                    retrieved.append({"chunk_id": cid, "score": None, "rank": None})
                continue
            if not isinstance(ret, dict):
                findings.schema("query", qid,
                                "each retrieved entry must be an object or a chunk id string")
                continue
            check_unknown(findings, ret, RETRIEVED_FIELDS, "query", qid, "retrieved")
            cid = valid_id(findings, ret.get("chunk_id"), "query", qid,
                           "retrieved.chunk_id")
            if cid is None:
                continue
            score = ret.get("score")
            if score is not None and not (is_num(score) and abs(score) <= 1e6):
                findings.schema("query", qid,
                                f"retrieved score for chunk {cid} must be a finite number or null")
                score = None
            rank = ret.get("rank")
            if rank is not None and not is_int(rank):
                findings.schema("query", qid,
                                f"retrieved rank for chunk {cid} must be an integer or null")
                rank = None
            retrieved.append({"chunk_id": cid, "score": score, "rank": rank})
        q["retrieved"] = retrieved
        # answer / claims
        q["claims"] = None
        answer_raw = entry.get("answer")
        if answer_raw is not None:
            if not isinstance(answer_raw, dict):
                findings.schema("query", qid, "query.answer must be an object or null")
            else:
                check_unknown(findings, answer_raw, ANSWER_FIELDS, "query", qid,
                              "answer")
                claims_raw = answer_raw.get("claims")
                if not isinstance(claims_raw, list):
                    findings.schema("query", qid,
                                    "answer.claims is required and must be a list")
                    claims_raw = []
                if len(claims_raw) > MAX_CLAIMS_PER_QUERY:
                    raise InputError(f"query {qid} claims exceeds the plausibility cap")
                claims = []
                seen_claims = Counter()
                for claim in claims_raw:
                    if not isinstance(claim, dict):
                        findings.schema("query", qid, "each claim must be an object")
                        continue
                    check_unknown(findings, claim, CLAIM_FIELDS, "query", qid, "claim")
                    claim_id = valid_id(findings, claim.get("claim_id"), "query",
                                        qid, "claim.claim_id")
                    if claim_id is None:
                        continue
                    seen_claims[claim_id] += 1
                    if seen_claims[claim_id] > 1:
                        findings.add("duplicate-id", "query", qid,
                                     f"claim_id {claim_id} appears twice in query {qid}; keeping the first")
                        continue
                    citations = _id_list(findings, claim.get("citations"), "query",
                                         qid, "claim.citations",
                                         MAX_CITATIONS_PER_CLAIM) \
                        if "citations" in claim else []
                    if "citations" not in claim:
                        findings.schema("query", qid,
                                        f"claim {claim_id} must declare citations (possibly empty)")
                    claims.append({"claim_id": claim_id, "citations": citations})
                q["claims"] = claims
        # latency / cost
        latency = entry.get("latency_ms")
        if not is_num(latency) or not (0 <= latency <= 3_600_000):
            findings.schema("query", qid,
                            "query.latency_ms is required and must be a number 0..3600000")
            latency = None
        q["latency_ms"] = latency
        cost = entry.get("cost_usd")
        if cost is not None and not (is_num(cost) and 0 <= cost <= 1000):
            findings.schema("query", qid,
                            "query.cost_usd must be a number 0..1000 or null")
            cost = None
        q["cost_usd"] = cost
        queries.append(q)

    # --- embedded baseline ---
    baseline = None
    baseline_raw = raw.get("baseline")
    if baseline_raw is not None:
        baseline = normalize_baseline(baseline_raw, findings)

    # --- declared metrics ---
    declared = None
    declared_raw = raw.get("declared_metrics")
    if declared_raw is not None:
        if not isinstance(declared_raw, dict):
            findings.schema("export", "export",
                            "declared_metrics must be an object or null")
        else:
            check_unknown(findings, declared_raw, DECLARED_FIELDS, "export",
                          "export", "declared_metrics")
            declared = {}
            for key, value in declared_raw.items():
                if key not in DECLARED_FIELDS:
                    continue
                if key.endswith("_at_k"):
                    if not isinstance(value, dict) or not value:
                        findings.schema("export", "export",
                                        f"declared_metrics.{key} must be a non-empty object mapping k to a rate")
                        continue
                    per_k = {}
                    for k_str, rate in value.items():
                        if not (isinstance(k_str, str) and k_str.isdigit()
                                and len(k_str) <= 3
                                and 1 <= int(k_str) <= 100 and is_num(rate)
                                and 0 <= rate <= 1):
                            findings.schema(
                                "export", "export",
                                f"declared_metrics.{key} entries must map k (1..100) to a rate 0..1")
                            continue
                        per_k[int(k_str)] = float(rate)
                    declared[key] = per_k
                else:
                    if not (is_num(value) and 0 <= value <= 1):
                        findings.schema("export", "export",
                                        f"declared_metrics.{key} must be a rate 0..1")
                        continue
                    declared[key] = float(value)

    return {
        "generated_at": generated_at,
        "environment": environment,
        "index": index,
        "corpus": corpus,
        "query_embedding": query_embedding,
        "queries": queries,
        "baseline": baseline,
        "declared_metrics": declared,
        "embedded_policy": raw.get("policy"),
    }


def normalize_baseline(baseline_raw, findings):
    if not isinstance(baseline_raw, dict):
        findings.schema("baseline", "baseline", "baseline must be an object or null")
        return None
    check_unknown(findings, baseline_raw, BASELINE_FIELDS, "baseline",
                  "baseline", "baseline")
    label = opt_str(findings, baseline_raw, "label", "baseline", "baseline",
                    "baseline") or "baseline"
    results_raw = baseline_raw.get("results")
    if not isinstance(results_raw, list):
        findings.schema("baseline", "baseline",
                        "baseline.results is required and must be a list")
        results_raw = []
    if len(results_raw) > MAX_QUERIES:
        raise InputError("baseline.results exceeds the plausibility cap")
    results = {}
    for entry in results_raw:
        if not isinstance(entry, dict):
            findings.schema("baseline", "baseline",
                            "each baseline result must be an object")
            continue
        check_unknown(findings, entry, BASELINE_RESULT_FIELDS, "baseline",
                      "baseline", "baseline result")
        qid = valid_id(findings, entry.get("query_id"), "baseline", "baseline",
                       "baseline result.query_id")
        if qid is None:
            continue
        if qid in results:
            findings.add("duplicate-id", "baseline", qid,
                         f"baseline has two results for query {qid}; keeping the first")
            continue
        retrieved_ids = []
        ret_raw = entry.get("retrieved")
        if not isinstance(ret_raw, list):
            findings.schema("baseline", qid,
                            "baseline result.retrieved is required and must be a list")
            ret_raw = []
        if len(ret_raw) > MAX_RETRIEVED_PER_QUERY:
            raise InputError(f"baseline query {qid} retrieved exceeds the cap")
        for ret in ret_raw:
            cid = ret.get("chunk_id") if isinstance(ret, dict) else ret
            cid = valid_id(findings, cid, "baseline", qid, "baseline retrieved")
            if cid is not None:
                retrieved_ids.append(cid)
        relevant = None
        if entry.get("relevant") is not None:
            relevant = {}
            if not isinstance(entry["relevant"], list):
                findings.schema("baseline", qid,
                                "baseline result.relevant must be a list or null")
            else:
                for rel in entry["relevant"]:
                    if isinstance(rel, dict):
                        cid = valid_id(findings, rel.get("chunk_id"), "baseline",
                                       qid, "baseline relevant.chunk_id")
                        grade = rel.get("grade")
                        if cid is not None and is_int(grade) \
                                and 0 <= grade <= MAX_GRADE:
                            relevant[cid] = grade
                        elif cid is not None:
                            findings.schema("baseline", qid,
                                            f"baseline relevant grade for chunk {cid} must be an integer 0..{MAX_GRADE}")
        results[qid] = {"retrieved_ids": retrieved_ids, "relevant": relevant}
    return {"label": label, "results": results}


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------
def _round(value, digits=6):
    return None if value is None else round(float(value), digits)


def aggregate_metrics(queries, k_values):
    """Macro/micro aggregates with honest denominators. queries: normalized."""
    eligible = [q for q in queries
                if any(g >= 1 for g in q["relevant"].values())]
    out = {
        "queries": len(queries),
        "eligible_queries": len(eligible),
        "queries_without_relevant": len(queries) - len(eligible),
        "total_relevant": sum(sum(1 for g in q["relevant"].values() if g >= 1)
                              for q in queries),
        "empty_results": sum(1 for q in queries if not q["retrieved"]),
        "per_k": {},
    }
    out["empty_result_rate"] = _round(out["empty_results"] / len(queries)
                                      if queries else None)
    for k in k_values:
        recalls = [recall_at_k([r["chunk_id"] for r in q["retrieved"]],
                               q["relevant"], k) for q in eligible]
        precisions = [precision_at_k([r["chunk_id"] for r in q["retrieved"]],
                                     q["relevant"], k) for q in queries]
        prec_returned = [precision_at_returned(
            [r["chunk_id"] for r in q["retrieved"]], q["relevant"], k)
            for q in queries]
        prec_returned = [p for p in prec_returned if p is not None]
        hits = [hit_at_k([r["chunk_id"] for r in q["retrieved"]],
                         q["relevant"], k) for q in eligible]
        ndcgs = [ndcg_at_k([r["chunk_id"] for r in q["retrieved"]],
                           q["relevant"], k) for q in eligible]
        total_hits = sum(len(_hits([r["chunk_id"] for r in q["retrieved"]],
                                   q["relevant"], k)) for q in queries)
        out["per_k"][str(k)] = {
            "recall_macro": _round(mean(recalls)),
            "recall_micro": _round(total_hits / out["total_relevant"]
                                   if out["total_relevant"] else None),
            "precision_macro": _round(mean(precisions)),
            "precision_micro": _round(total_hits / (len(queries) * k)
                                      if queries else None),
            "precision_at_returned_macro": _round(mean(prec_returned)),
            "precision_at_returned_denominator": len(prec_returned),
            "hit_rate": _round(mean(hits)),
            "ndcg_macro": _round(mean(ndcgs)),
            "hits": total_hits,
            "eligible_denominator": len(eligible),
            "all_queries_denominator": len(queries),
            "queries_returning_less_than_k": sum(
                1 for q in queries if len(q["retrieved"]) < k),
        }
    rrs = [reciprocal_rank([r["chunk_id"] for r in q["retrieved"]],
                           q["relevant"]) for q in eligible]
    aps = [average_precision([r["chunk_id"] for r in q["retrieved"]],
                             q["relevant"]) for q in eligible]
    out["mrr"] = _round(mean(rrs))
    out["map"] = _round(mean(aps))
    out["mrr_denominator"] = len(eligible)
    out["map_denominator"] = len(eligible)
    return out


def evaluate(raw_export, policy_file_raw=None, baseline_export_raw=None,
             now=None, redact_unknown_policy_fields=False):
    """Run the full gate. Returns the report dict (unmasked)."""
    if now is None:
        now = datetime.now(timezone.utc)
    findings = Findings()
    data = normalize_export(raw_export, findings)
    embedded_policy = data["embedded_policy"]
    if embedded_policy is not None and not isinstance(embedded_policy, dict):
        findings.add("policy-validation", "policy", "embedded",
                     "embedded policy must be an object or null")
        embedded_policy = None
    policy, attempted_policy, policy_source = resolve_policy(
        embedded_policy, policy_file_raw, findings,
        redact_unknown_fields=redact_unknown_policy_fields)
    primary_k = policy["primary_k"]
    k_values = policy["k_values"]
    queries = data["queries"]
    chunks = data["corpus"]["chunks"]
    chunk_ids = {c["chunk_id"] for c in chunks}
    query_ids = {q["query_id"] for q in queries}

    # --- export freshness / emptiness ---
    findings.checks_run += 1
    age_hours = (now - data["generated_at"]).total_seconds() / 3600.0
    if age_hours < -policy["future_tolerance_minutes"] / 60.0:
        findings.add("future-export", "export", "export",
                     f"generated_at {fmt_ts(data['generated_at'])} is in the future relative to {fmt_ts(now)}",
                     evidence={"age_hours": _round(age_hours, 3)})
    elif age_hours > policy["max_export_age_hours"]:
        findings.add("stale-export", "export", "export",
                     f"export is {age_hours:.1f}h old, over the {policy['max_export_age_hours']}h limit",
                     evidence={"age_hours": _round(age_hours, 3)})
    if not queries or not chunks:
        findings.add("empty-export", "export", "export",
                     f"export has {len(queries)} queries and {len(chunks)} corpus chunks; empty proves nothing",
                     evidence={"queries": len(queries), "chunks": len(chunks)})

    # --- index / corpus pinning + embedding identity ---
    index, corpus = data["index"], data["corpus"]
    findings.checks_run += 4
    if index["corpus_version"] and corpus["version"] \
            and index["corpus_version"] != corpus["version"]:
        findings.add("corpus-version-mismatch", "index", index["index_id"],
                     f"index was built from corpus version {index['corpus_version']!r} but the export pins corpus version {corpus['version']!r}")
    if index["built_at"] and corpus["updated_at"] \
            and index["built_at"] < corpus["updated_at"]:
        findings.add("stale-index", "index", index["index_id"],
                     f"index built_at {fmt_ts(index['built_at'])} predates corpus updated_at {fmt_ts(corpus['updated_at'])}")
    if policy["max_index_age_hours"] is not None:
        if index["built_at"] is None:
            findings.skipped["index_age_no_built_at"] += 1
        else:
            index_age = (now - index["built_at"]).total_seconds() / 3600.0
            if index_age > policy["max_index_age_hours"]:
                findings.add("stale-index", "index", index["index_id"],
                             f"index is {index_age:.1f}h old, over the {policy['max_index_age_hours']}h limit",
                             evidence={"index_age_hours": _round(index_age, 3)})
    else:
        findings.skipped["index_age_not_configured"] += 1
    for label, declared_count in (("index", index["chunk_count"]),
                                  ("corpus", corpus["chunk_count"])):
        if declared_count is not None and declared_count != len(chunks):
            findings.add("chunk-count-mismatch", label,
                         index["index_id"] if label == "index" else "corpus",
                         f"{label} declares {declared_count} chunks but {len(chunks)} were exported",
                         evidence={"declared": declared_count,
                                   "exported": len(chunks)})
    qemb = data["query_embedding"]
    if index["embedding_model"] and qemb["model"] and (
            index["embedding_model"] != qemb["model"]
            or index["embedding_version"] != qemb["version"]):
        findings.add("embedding-mismatch", "index", index["index_id"],
                     f"index embedding {index['embedding_model']!r}@{index['embedding_version']!r} != query embedding {qemb['model']!r}@{qemb['version']!r}")
    for q in queries:
        if q["embedding_model"] is not None or q["embedding_version"] is not None:
            findings.checks_run += 1
            model = q["embedding_model"] or qemb["model"]
            version = q["embedding_version"] or qemb["version"]
            if index["embedding_model"] and (
                    model != index["embedding_model"]
                    or version != index["embedding_version"]):
                findings.add("embedding-mismatch", "query", q["query_id"],
                             f"query {q['query_id']} embedded with {model!r}@{version!r}, index uses {index['embedding_model']!r}@{index['embedding_version']!r}")

    # --- corpus hygiene: duplicate / near-duplicate content ---
    findings.checks_run += len(chunks)
    def duplicate_rate(key):
        groups = defaultdict(list)
        for c in chunks:
            if c[key]:
                # Hash comparison is case-insensitive: the same digest in
                # upper/lower case is the same content.
                groups[c[key].casefold()].append(c["chunk_id"])
        dup_groups = {h: ids for h, ids in groups.items() if len(ids) > 1}
        extra = sum(len(ids) - 1 for ids in dup_groups.values())
        return dup_groups, extra, (extra / len(chunks) if chunks else 0.0)
    dup_groups, dup_extra, dup_rate = duplicate_rate("content_hash")
    if dup_groups:
        severity = "fail" if dup_rate > policy["max_duplicate_content_rate"] else "warn"
        findings.add("duplicate-content", "corpus", "corpus",
                     f"{dup_extra} extra chunks share a content_hash with another chunk ({dup_rate:.2%} of corpus, limit {policy['max_duplicate_content_rate']:.2%})",
                     severity=severity,
                     evidence={"duplicate_groups": len(dup_groups),
                               "extra_chunks": dup_extra,
                               "rate": _round(dup_rate),
                               "example_chunk_ids": sorted(
                                   next(iter(dup_groups.values())))[:5]})
    near_groups, near_extra, near_rate = duplicate_rate("normalized_hash")
    # Near-duplicates that are already exact duplicates are not double-counted
    # as a separate signal unless some group mixes content hashes.
    mixed_near = {}
    by_id = {c["chunk_id"]: c for c in chunks}
    for h, ids in near_groups.items():
        if len({(by_id[i]["content_hash"] or "").casefold()
                for i in ids}) > 1:
            mixed_near[h] = ids
    if mixed_near:
        extra = sum(len(ids) - 1 for ids in mixed_near.values())
        rate = extra / len(chunks) if chunks else 0.0
        severity = "fail" if rate > policy["max_near_duplicate_rate"] else "warn"
        findings.add("near-duplicate-content", "corpus", "corpus",
                     f"{extra} extra chunks are near-duplicates (same normalized_hash, different content) ({rate:.2%} of corpus, limit {policy['max_near_duplicate_rate']:.2%})",
                     severity=severity,
                     evidence={"near_duplicate_groups": len(mixed_near),
                               "extra_chunks": extra, "rate": _round(rate)})
    elif not any(c["normalized_hash"] for c in chunks):
        findings.skipped["near_duplicate_no_normalized_hash"] += 1

    # --- leakage: eval data inside index/corpus ---
    query_text_hashes = {q["text_hash"].casefold(): q["query_id"]
                         for q in queries if q["text_hash"]}
    normalized_queries = [(q["query_id"], normalize_text(q["text"]))
                          for q in queries if q["text"]
                          and len(normalize_text(q["text"])) >= 20]
    for c in chunks:
        findings.checks_run += 1
        meta = c["metadata"]
        reasons = []
        if meta["origin"] and not is_corpus_origin(meta["origin"]):
            reasons.append(f"chunk origin is {meta['origin']!r}, not 'corpus'")
        # Any eval-query/gold-label metadata in the index is leakage,
        # even when the named ids are outside this eval set: gold labels
        # do not belong in index metadata at all, and naming other ids
        # must not be an evasion.
        if meta["contains_query_ids"]:
            reasons.append(
                "chunk metadata lists eval query ids "
                f"{sorted(set(meta['contains_query_ids']))[:5]}")
        if meta["gold_for_query_ids"]:
            reasons.append(
                "chunk metadata exposes gold labels for queries "
                f"{sorted(set(meta['gold_for_query_ids']))[:5]}")
        content_key = (c["content_hash"] or "").casefold()
        if content_key in query_text_hashes:
            reasons.append(f"chunk content_hash equals the text_hash of eval query {query_text_hashes[content_key]}")
        normalized_key = (c["normalized_hash"] or "").casefold()
        if normalized_key and normalized_key in query_text_hashes:
            reasons.append(f"chunk normalized_hash equals the text_hash of eval query {query_text_hashes[normalized_key]}")
        if c["text"] and normalized_queries:
            chunk_norm = normalize_text(c["text"])
            for qid, qnorm in normalized_queries:
                if qnorm in chunk_norm:
                    reasons.append(f"chunk text contains the full text of eval query {qid}")
                    break
        if reasons:
            findings.add("eval-leakage", "corpus", c["chunk_id"],
                         f"chunk {c['chunk_id']}: " + "; ".join(reasons),
                         evidence={"reasons": reasons})

    # --- per-query structural checks ---
    tie_pairs = 0
    for q in queries:
        findings.checks_run += 1
        retrieved_ids = [r["chunk_id"] for r in q["retrieved"]]
        dangling = sorted({cid for cid in retrieved_ids if cid not in chunk_ids}
                          | {cid for cid in q["relevant"] if cid not in chunk_ids})
        if dangling:
            findings.add("dangling-reference", "query", q["query_id"],
                         f"query {q['query_id']} references chunks not in the corpus: {dangling[:5]}",
                         evidence={"chunk_ids": dangling[:20],
                                   "count": len(dangling)})
        dup_ret = [cid for cid, n in Counter(retrieved_ids).items() if n > 1]
        if dup_ret:
            findings.add("duplicate-retrieved", "query", q["query_id"],
                         f"query {q['query_id']} retrieved list repeats chunks {sorted(dup_ret)[:5]}",
                         evidence={"chunk_ids": sorted(dup_ret)[:20]})
        # Compare consecutive non-null scores: a null score must not
        # hide an increase across it.
        last_score = None
        for pos, r in enumerate(q["retrieved"], start=1):
            score = r["score"]
            if score is None:
                continue
            if last_score is not None:
                if last_score < score:
                    findings.add("score-order", "query", q["query_id"],
                                 f"query {q['query_id']} scores increase at rank {pos} ({last_score} -> {score}); list is not in rank order")
                    last_score = score
                    break
                if last_score == score:
                    tie_pairs += 1
            last_score = score
        for pos, r in enumerate(q["retrieved"], start=1):
            if r["rank"] is not None and r["rank"] != pos:
                findings.add("rank-mismatch", "query", q["query_id"],
                             f"query {q['query_id']} chunk {r['chunk_id']} declares rank {r['rank']} at list position {pos}")
                break

    # --- aggregate metrics + floors ---
    metrics = aggregate_metrics(queries, k_values)
    metrics["score_tie_pairs"] = tie_pairs
    findings.checks_run += len(queries) * len(k_values)
    pk = metrics["per_k"].get(str(primary_k), {})
    floor_checks = [
        ("recall@%d" % primary_k, pk.get("recall_macro"),
         policy["min_recall_at_primary"]),
        ("precision@%d" % primary_k, pk.get("precision_macro"),
         policy["min_precision_at_primary"]),
        ("hit_rate@%d" % primary_k, pk.get("hit_rate"),
         policy["min_hit_rate_at_primary"]),
        ("ndcg@%d" % primary_k, pk.get("ndcg_macro"),
         policy["min_ndcg_at_primary"]),
        ("mrr", metrics["mrr"], policy["min_mrr"]),
        ("map", metrics["map"], policy["min_map"]),
    ]
    for name, value, floor in floor_checks:
        findings.checks_run += 1
        if value is None:
            findings.skipped[f"metric_floor_{name}_undefined"] += 1
            continue
        if value < floor:
            findings.add("metric-floor", "metric", name,
                         f"{name} = {value:.4f} is below the policy floor {floor:.4f} (eligible denominator {metrics['eligible_queries']}/{metrics['queries']} queries)",
                         evidence={"metric": name, "value": value, "floor": floor})
    if queries and len(queries) < policy["small_sample_warn_below"]:
        findings.add("small-eval-set", "export", "export",
                     f"only {len(queries)} queries (warn below {policy['small_sample_warn_below']}); metrics are directional, not confident",
                     evidence={"queries": len(queries)})
    if queries:
        no_rel_rate = metrics["queries_without_relevant"] / len(queries)
        if no_rel_rate > policy["max_no_relevant_rate"]:
            findings.add("no-relevant-query", "export", "export",
                         f"{metrics['queries_without_relevant']}/{len(queries)} queries ({no_rel_rate:.2%}) have no relevant chunks, over the {policy['max_no_relevant_rate']:.2%} limit",
                         evidence={"rate": _round(no_rel_rate)})
        if metrics["empty_result_rate"] is not None \
                and metrics["empty_result_rate"] > policy["max_empty_result_rate"]:
            findings.add("empty-result-rate", "export", "export",
                         f"empty-result rate {metrics['empty_result_rate']:.2%} ({metrics['empty_results']}/{len(queries)}) exceeds the {policy['max_empty_result_rate']:.2%} limit",
                         evidence={"rate": _round(metrics["empty_result_rate"])})

    # --- per-segment slices ---
    segments = {}
    for dim in SEGMENT_DIMENSIONS:
        by_value = defaultdict(list)
        for q in queries:
            by_value[q[dim]].append(q)
        segments[dim] = {}
        for value in sorted(by_value):
            slice_queries = by_value[value]
            agg = aggregate_metrics(slice_queries, [primary_k])
            spk = agg["per_k"][str(primary_k)]
            entry = {
                "queries": agg["queries"],
                "eligible_queries": agg["eligible_queries"],
                "recall_at_primary": spk["recall_macro"],
                "ndcg_at_primary": spk["ndcg_macro"],
                "hit_rate_at_primary": spk["hit_rate"],
                "empty_result_rate": _round(agg["empty_result_rate"]),
            }
            segments[dim][value] = entry
            findings.checks_run += 1
            subject = f"{dim}={value}"
            if agg["eligible_queries"] < policy["segment_min_queries"]:
                findings.add("small-segment", "segment", subject,
                             f"segment {subject} has only {agg['eligible_queries']} eligible queries (gate needs {policy['segment_min_queries']}); its floor is not enforced",
                             evidence={"eligible_queries": agg["eligible_queries"]})
                continue
            if spk["recall_macro"] is not None \
                    and spk["recall_macro"] < policy["segment_min_recall"]:
                findings.add("segment-floor", "segment", subject + ":recall",
                             f"segment {subject} recall@{primary_k} = {spk['recall_macro']:.4f} below the slice floor {policy['segment_min_recall']:.4f} ({agg['eligible_queries']} eligible queries)",
                             evidence={"metric": "recall", "value": spk["recall_macro"],
                                       "floor": policy["segment_min_recall"]})
            if spk["ndcg_macro"] is not None \
                    and spk["ndcg_macro"] < policy["segment_min_ndcg"]:
                findings.add("segment-floor", "segment", subject + ":ndcg",
                             f"segment {subject} ndcg@{primary_k} = {spk['ndcg_macro']:.4f} below the slice floor {policy['segment_min_ndcg']:.4f} ({agg['eligible_queries']} eligible queries)",
                             evidence={"metric": "ndcg", "value": spk["ndcg_macro"],
                                       "floor": policy["segment_min_ndcg"]})

    # --- citation grounding ---
    total_claims = cited_claims = total_citations = 0
    fabricated_citations = nonrelevant_citations = retrieved_citations = 0
    queries_with_claims = 0
    for q in queries:
        if not q["claims"]:
            continue
        queries_with_claims += 1
        retrieved_set = {r["chunk_id"] for r in q["retrieved"]}
        fabricated_here = []
        for claim in q["claims"]:
            findings.checks_run += 1
            total_claims += 1
            claim_cited = False
            for cid in claim["citations"]:
                total_citations += 1
                if cid in retrieved_set:
                    retrieved_citations += 1
                    claim_cited = True
                    if q["relevant"].get(cid, 0) < 1:
                        nonrelevant_citations += 1
                else:
                    fabricated_citations += 1
                    fabricated_here.append(cid)
            if claim_cited:
                cited_claims += 1
        if fabricated_here:
            unknown = sorted({c for c in fabricated_here if c not in chunk_ids})
            findings.add("fabricated-citation", "query", q["query_id"],
                         f"query {q['query_id']} answer cites {len(fabricated_here)} chunk(s) not retrieved for that query: {sorted(set(fabricated_here))[:5]}"
                         + (f" ({len(unknown)} not in the corpus at all)" if unknown else ""),
                         evidence={"chunk_ids": sorted(set(fabricated_here))[:20],
                                   "count": len(fabricated_here),
                                   "unknown_chunk_ids": unknown[:20]})
    citation_coverage = cited_claims / total_claims if total_claims else None
    claim_evidence_rate = (queries_with_claims / len(queries)
                           if queries else None)
    citations_report = {
        "queries": len(queries),
        "queries_with_claims": queries_with_claims,
        "claim_evidence_rate": _round(claim_evidence_rate),
        "claims": total_claims,
        "cited_claims": cited_claims,
        "coverage": _round(citation_coverage),
        "total_citations": total_citations,
        "retrieved_citations": retrieved_citations,
        "fabricated_citations": fabricated_citations,
        "nonrelevant_citations": nonrelevant_citations,
        "nonrelevant_citation_rate": _round(
            nonrelevant_citations / retrieved_citations
            if retrieved_citations else None),
    }
    if total_claims == 0:
        findings.skipped["citation_grounding_no_claims"] += 1
        if queries:
            findings.add("missing-citation-evidence", "export", "export",
                         "no answer claims were exported; citation grounding is unchecked")
    else:
        # Partial evidence never earns a clean PASS: coverage measured
        # on 1 of 12 queries says nothing about the other 11.
        if claim_evidence_rate is not None \
                and claim_evidence_rate < policy["min_claim_evidence_rate"]:
            findings.add(
                "partial-citation-evidence", "export", "export",
                f"only {queries_with_claims}/{len(queries)} queries "
                f"({claim_evidence_rate:.2%}) carry answer claims, below "
                f"the {policy['min_claim_evidence_rate']:.2%} evidence "
                "floor; citation grounding is unchecked for the rest",
                evidence={"queries_with_claims": queries_with_claims,
                          "queries": len(queries),
                          "rate": _round(claim_evidence_rate),
                          "floor": policy["min_claim_evidence_rate"]})
        if citation_coverage < policy["min_citation_coverage"]:
            findings.add("citation-coverage", "export", "export",
                         f"citation coverage {citation_coverage:.2%} ({cited_claims}/{total_claims} claims cite a retrieved chunk) below the {policy['min_citation_coverage']:.2%} floor",
                         evidence={"coverage": _round(citation_coverage)})
        if retrieved_citations and \
                nonrelevant_citations / retrieved_citations \
                > policy["max_nonrelevant_citation_rate"]:
            findings.add("nonrelevant-citation", "export", "export",
                         f"{nonrelevant_citations}/{retrieved_citations} retrieved citations point at non-relevant chunks, over the {policy['max_nonrelevant_citation_rate']:.2%} limit")

    # --- latency / cost budgets ---
    latencies = sorted(q["latency_ms"] for q in queries
                       if q["latency_ms"] is not None)
    latency_evidence_rate = (len(latencies) / len(queries)
                             if queries else None)
    latency_report = {
        "queries": len(queries),
        "queries_with_latency": len(latencies),
        "latency_evidence_rate": _round(latency_evidence_rate),
        "p50_ms": _round(percentile_nearest_rank(latencies, 50), 3),
        "p95_ms": _round(percentile_nearest_rank(latencies, 95), 3),
        "p99_ms": _round(percentile_nearest_rank(latencies, 99), 3),
        "mean_ms": _round(mean(latencies), 3),
        "max_ms": _round(max(latencies), 3) if latencies else None,
    }
    findings.checks_run += 2
    if queries and latency_evidence_rate is not None \
            and 0 < latency_evidence_rate \
            < policy["min_latency_evidence_rate"]:
        findings.add(
            "partial-latency-evidence", "export", "export",
            f"only {len(latencies)}/{len(queries)} queries "
            f"({latency_evidence_rate:.2%}) carry valid latency_ms, "
            f"below the {policy['min_latency_evidence_rate']:.2%} "
            "evidence floor; percentiles cover a sliver only",
            evidence={"queries_with_latency": len(latencies),
                      "queries": len(queries),
                      "rate": _round(latency_evidence_rate),
                      "floor": policy["min_latency_evidence_rate"]})
    if latency_report["p50_ms"] is not None \
            and latency_report["p50_ms"] > policy["max_latency_p50_ms"]:
        findings.add("latency-budget", "metric", "latency_p50_ms",
                     f"latency p50 {latency_report['p50_ms']}ms exceeds the {policy['max_latency_p50_ms']}ms budget")
    if latency_report["p95_ms"] is not None \
            and latency_report["p95_ms"] > policy["max_latency_p95_ms"]:
        findings.add("latency-budget", "metric", "latency_p95_ms",
                     f"latency p95 {latency_report['p95_ms']}ms exceeds the {policy['max_latency_p95_ms']}ms budget")
    costs = [q["cost_usd"] for q in queries if q["cost_usd"] is not None]
    cost_evidence_rate = len(costs) / len(queries) if queries else None
    cost_report = {
        "queries": len(queries),
        "queries_with_cost": len(costs),
        "cost_evidence_rate": _round(cost_evidence_rate),
        "mean_usd": _round(mean(costs), 6),
        "total_usd": _round(sum(costs), 6) if costs else None,
        "max_usd": _round(max(costs), 6) if costs else None,
    }
    if not costs:
        findings.skipped["cost_budget_no_cost_data"] += 1
        if queries:
            findings.add("missing-cost-evidence", "export", "export",
                         "no per-query cost_usd was exported; the cost budget is unchecked")
    else:
        findings.checks_run += 1
        if cost_evidence_rate is not None \
                and cost_evidence_rate < policy["min_cost_evidence_rate"]:
            findings.add(
                "partial-cost-evidence", "export", "export",
                f"only {len(costs)}/{len(queries)} queries "
                f"({cost_evidence_rate:.2%}) carry cost_usd, below the "
                f"{policy['min_cost_evidence_rate']:.2%} evidence floor; "
                "the mean cost covers a sliver only",
                evidence={"queries_with_cost": len(costs),
                          "queries": len(queries),
                          "rate": _round(cost_evidence_rate),
                          "floor": policy["min_cost_evidence_rate"]})
        if cost_report["mean_usd"] > policy["max_cost_per_query_usd"]:
            findings.add("cost-budget", "metric", "cost_per_query_usd",
                         f"mean cost per query ${cost_report['mean_usd']} exceeds the ${policy['max_cost_per_query_usd']} budget ({len(costs)} queries with cost)")
        if policy["max_total_cost_usd"] is not None \
                and cost_report["total_usd"] > policy["max_total_cost_usd"]:
            findings.add("cost-budget", "metric", "total_cost_usd",
                         f"total cost ${cost_report['total_usd']} exceeds the ${policy['max_total_cost_usd']} budget")

    # --- declared metrics cross-check (recompute, never trust) ---
    declared = data["declared_metrics"]
    if declared is None:
        findings.skipped["declared_metrics_absent"] += 1
    else:
        extra_ks = sorted({k for key, per_k in declared.items()
                           if isinstance(per_k, dict) for k in per_k}
                          - set(k_values))
        recomputed = aggregate_metrics(queries, sorted(set(k_values + extra_ks))) \
            if extra_ks else metrics
        tol = policy["declared_metric_tolerance"]
        def compare(name, declared_value, actual):
            findings.checks_run += 1
            if actual is None:
                findings.add("declared-metric-mismatch", "metric", name,
                             f"declared {name} = {declared_value} but the metric is undefined on the raw data (no eligible queries)")
            elif abs(declared_value - actual) > tol:
                findings.add("declared-metric-mismatch", "metric", name,
                             f"declared {name} = {declared_value:.6f} but recomputation from raw data gives {actual:.6f} (tolerance {tol})",
                             evidence={"declared": declared_value,
                                       "recomputed": _round(actual)})
        for key, field in (("recall_at_k", "recall_macro"),
                           ("precision_at_k", "precision_macro"),
                           ("hit_rate_at_k", "hit_rate"),
                           ("ndcg_at_k", "ndcg_macro")):
            for k, value in sorted(declared.get(key, {}).items()):
                compare(f"{key[:-5]}@{k}", value,
                        recomputed["per_k"][str(k)][field])
        if "mrr" in declared:
            compare("mrr", declared["mrr"], metrics["mrr"])
        if "map" in declared:
            compare("map", declared["map"], metrics["map"])
        if "empty_result_rate" in declared:
            compare("empty_result_rate", declared["empty_result_rate"],
                    metrics["empty_result_rate"])
        if "citation_coverage" in declared:
            compare("citation_coverage", declared["citation_coverage"],
                    citation_coverage)

    # --- baseline regression (paired per-query deltas) ---
    baseline = data["baseline"]
    if baseline_export_raw is not None:
        if baseline is not None:
            findings.add("ambiguous-baseline", "baseline", "baseline",
                         "both an embedded baseline and a --baseline export were supplied; using --baseline")
        base_findings = Findings()
        base_data = normalize_export(baseline_export_raw, base_findings)
        for item in base_findings.items:
            item["message"] = "baseline export: " + item["message"]
            findings.items.append(item)
        baseline = {"label": "baseline-export", "results": {
            q["query_id"]: {
                "retrieved_ids": [r["chunk_id"] for r in q["retrieved"]],
                "relevant": q["relevant"],
            } for q in base_data["queries"]}}
    regression = None
    if baseline is None:
        findings.skipped["regression_no_baseline"] += 1
    else:
        regression = evaluate_regression(queries, baseline, policy, primary_k,
                                         findings, chunk_ids=chunk_ids)

    # --- waivers ---
    apply_waivers(findings, policy, now.date())

    # --- verdict ---
    unwaived_fails = [f for f in findings.items
                      if f["severity"] == "fail" and not f["waived"]]
    unwaived_warns = [f for f in findings.items
                      if f["severity"] == "warn" and not f["waived"]]
    waived = [f for f in findings.items if f["waived"]]
    if unwaived_fails:
        verdict = "FAIL"
    elif waived:
        verdict = "PASS_WITH_WAIVERS"
    elif unwaived_warns:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "PASS"

    report = {
        "tool": "rag-retrieval-quality-gate",
        "version": VERSION,
        "verdict": verdict,
        "as_of": fmt_ts(now),
        "generated_at": fmt_ts(data["generated_at"]),
        "environment": data["environment"],
        "policy_source": policy_source,
        "primary_k": primary_k,
        "k_values": k_values,
        "fingerprint": fingerprint(raw_export, policy, attempted_policy,
                                   baseline_export_raw=baseline_export_raw),
        "summary": {
            "checks_run": findings.checks_run,
            "skipped_checks": dict(sorted(findings.skipped.items())),
            "failures": len(unwaived_fails),
            "warnings": len(unwaived_warns),
            "waived": len(waived),
            "queries": len(queries),
            "chunks": len(chunks),
        },
        "metrics": metrics,
        "segments": segments,
        "citations": citations_report,
        "latency": latency_report,
        "cost": cost_report,
        "corpus": {
            "version": corpus["version"],
            "chunks": len(chunks),
            "duplicate_content_extra": dup_extra,
            "duplicate_content_rate": _round(dup_rate),
            "near_duplicate_groups": len(mixed_near),
        },
        "index": {
            "index_id": index["index_id"],
            "corpus_version": index["corpus_version"],
            "embedding_model": index["embedding_model"],
            "embedding_version": index["embedding_version"],
        },
        "regression": regression,
        "findings": sorted(findings.items,
                           key=lambda f: (0 if f["severity"] == "fail" else 1,
                                          f["rule"], f["subject_type"],
                                          f["subject_id"])),
        "remediation": remediation_plan(findings.items),
        "_identifiers": collect_identifiers(
            data, policy, baseline=baseline,
            findings_items=findings.items),
    }
    return report


def evaluate_regression(queries, baseline, policy, primary_k, findings,
                        chunk_ids=None):
    by_id = {q["query_id"]: q for q in queries}
    results = baseline["results"]
    paired = sorted(set(by_id) & set(results))
    only_candidate = sorted(set(by_id) - set(results))
    only_baseline = sorted(set(results) - set(by_id))
    if only_candidate or only_baseline:
        findings.add("unpaired-baseline-query", "baseline", "baseline",
                     f"{len(only_candidate)} queries only in candidate, {len(only_baseline)} only in baseline; paired comparison uses {len(paired)}",
                     evidence={"only_candidate": only_candidate[:20],
                               "only_baseline": only_baseline[:20]})
    # Baseline retrieved lists are validated like candidate lists:
    # dangling chunk references and repeats are findings, not silently
    # scored as misses.
    if chunk_ids is not None:
        for qid in sorted(results):
            base_ids = results[qid]["retrieved_ids"]
            dangling = sorted({cid for cid in base_ids
                               if cid not in chunk_ids})
            if dangling:
                findings.add(
                    "dangling-reference", "baseline", qid,
                    f"baseline result for query {qid} references chunks "
                    f"not in the corpus: {dangling[:5]}",
                    evidence={"chunk_ids": dangling[:20],
                              "count": len(dangling)})
            dup_base = sorted(cid for cid, n in Counter(base_ids).items()
                              if n > 1)
            if dup_base:
                findings.add(
                    "duplicate-retrieved", "baseline", qid,
                    f"baseline result for query {qid} retrieved list "
                    f"repeats chunks {dup_base[:5]}",
                    evidence={"chunk_ids": dup_base[:20]})
    deltas = {"recall": [], "ndcg": [], "rr": []}
    per_query = []
    eligible_paired = 0
    excluded_no_relevant = 0
    for qid in paired:
        findings.checks_run += 1
        q = by_id[qid]
        base = results[qid]
        if base["relevant"] is not None and base["relevant"] != q["relevant"]:
            findings.add("baseline-qrels-mismatch", "query", qid,
                         f"baseline qrels for query {qid} differ from candidate qrels")
            continue
        # Eligible-only denominators for EVERY regression metric,
        # reciprocal rank included: a no-relevant query has no defined
        # recall/nDCG/RR, and its 0-0 tie must not dilute the mean.
        if not any(g >= 1 for g in q["relevant"].values()):
            excluded_no_relevant += 1
            continue
        eligible_paired += 1
        cand_ids = [r["chunk_id"] for r in q["retrieved"]]
        base_ids = base["retrieved_ids"]
        entry = {"query_id": qid}
        for name, fn in (("recall", lambda ids: recall_at_k(ids, q["relevant"], primary_k)),
                         ("ndcg", lambda ids: ndcg_at_k(ids, q["relevant"], primary_k)),
                         ("rr", lambda ids: reciprocal_rank(ids, q["relevant"]))):
            cand, base_v = fn(cand_ids), fn(base_ids)
            if cand is None or base_v is None:
                entry[name + "_delta"] = None
                continue
            delta = cand - base_v
            deltas[name].append(delta)
            entry[name + "_delta"] = _round(delta)
        per_query.append(entry)
    report = {"label": baseline["label"], "paired_queries": len(paired),
              "eligible_paired_queries": eligible_paired,
              "excluded_no_relevant_queries": excluded_no_relevant,
              "only_candidate": len(only_candidate),
              "only_baseline": len(only_baseline), "primary_k": primary_k,
              "per_metric": {}, "per_query_deltas": per_query}
    tolerances = {"recall": policy["max_recall_drop"],
                  "ndcg": policy["max_ndcg_drop"],
                  "rr": policy["max_mrr_drop"]}
    labels = {"recall": f"recall@{primary_k}", "ndcg": f"ndcg@{primary_k}",
              "rr": "mrr"}
    for name, values in deltas.items():
        if not values:
            findings.skipped[f"regression_{name}_undefined"] += 1
            report["per_metric"][name] = {"paired_denominator": 0}
            continue
        wins = sum(1 for d in values if d > 1e-12)
        losses = sum(1 for d in values if d < -1e-12)
        ties = len(values) - wins - losses
        mean_delta = mean(values)
        sorted_d = sorted(values)
        median = (sorted_d[len(sorted_d) // 2] if len(sorted_d) % 2
                  else (sorted_d[len(sorted_d) // 2 - 1]
                        + sorted_d[len(sorted_d) // 2]) / 2)
        sign_p, sign_method, sign_display = sign_test(wins, losses)
        wil = wilcoxon_signed_rank(values)
        enough = (wins + losses) >= policy["min_paired_queries_for_significance"]
        significant = bool(enough and sign_p is not None
                           and sign_p < policy["significance_alpha"])
        report["per_metric"][name] = {
            "paired_denominator": len(values),
            "mean_delta": _round(mean_delta),
            "median_delta": _round(median),
            "wins": wins, "losses": losses, "ties": ties,
            "sign_test_p": _round(sign_p),
            "sign_test_p_display": sign_display,
            "sign_test_method": sign_method,
            "wilcoxon": ({k: _round(v) if isinstance(v, float) else v
                          for k, v in wil.items()} if wil else None),
            "significance_claimed": significant,
            "significance_note": (
                "sign test p < alpha on enough non-tied pairs"
                if significant else
                "no significance claimed (small sample or p >= alpha)"),
        }
        findings.checks_run += 1
        if mean_delta < -tolerances[name]:
            findings.add("regression-drop", "metric", labels[name],
                         f"{labels[name]} mean paired delta {mean_delta:.4f} vs baseline {baseline['label']!r} exceeds the {tolerances[name]:.4f} drop tolerance ({wins} wins / {losses} losses / {ties} ties over {len(values)} paired queries)",
                         evidence={"mean_delta": _round(mean_delta),
                                   "tolerance": tolerances[name]})
    nonzero = max((report["per_metric"][m].get("wins", 0)
                   + report["per_metric"][m].get("losses", 0)
                   for m in deltas), default=0)
    if paired and nonzero < policy["min_paired_queries_for_significance"]:
        findings.add("regression-small-sample", "baseline", "baseline",
                     f"only {nonzero} non-tied paired queries (significance needs {policy['min_paired_queries_for_significance']}); deltas are reported without significance claims",
                     evidence={"non_tied_pairs": nonzero})
    return report


def apply_waivers(findings, policy, as_of):
    waivers = policy.get("waivers") or []
    used = set()
    for waiver in waivers:
        problems = []
        if not isinstance(waiver, dict):
            problems.append("waiver must be an object")
            waiver = {}
        unknown = sorted(set(waiver) - WAIVER_FIELDS)
        if unknown:
            problems.append(f"unknown waiver fields {unknown}")
        rule = waiver.get("rule")
        subject_type = waiver.get("subject_type")
        subject_id = waiver.get("subject_id")
        reason = waiver.get("reason")
        requested = waiver.get("requested_by")
        approved = waiver.get("approved_by")
        expires_raw = waiver.get("expires_on")
        if rule not in RULES:
            problems.append(f"unknown rule {rule!r}")
        elif rule in INTEGRITY_RULES:
            problems.append(f"rule {rule} is an integrity finding and can never be waived")
        if subject_type not in SUBJECT_TYPES:
            problems.append(f"subject_type must be one of {sorted(SUBJECT_TYPES)}")
        if not isinstance(subject_id, str) or not subject_id:
            problems.append("subject_id must be a non-empty string")
        if not substantive_reason(reason):
            problems.append(
                "reason must be substantive (>= 12 characters, >= 3 "
                "distinct words, >= 2 words of >= 4 characters, >= 8 "
                "distinct alphanumeric characters; repeated-character "
                "or filler-word patterns fail)")
        if not isinstance(requested, str) or not requested.strip() \
                or not isinstance(approved, str) or not approved.strip():
            problems.append("requested_by and approved_by are required")
        elif same_person(requested, approved):
            problems.append("approved_by must differ from requested_by")
        expires = None
        if isinstance(expires_raw, str) \
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", expires_raw):
            try:
                expires = date.fromisoformat(expires_raw)
            except ValueError:
                expires = None
        if expires is None:
            problems.append("expires_on must be a strict YYYY-MM-DD date")
        elif expires <= as_of:
            problems.append(f"waiver expired on {expires_raw}")
        elif expires > as_of + timedelta(days=policy["waiver_max_days"]):
            problems.append(
                f"expires_on {expires_raw} exceeds the {policy['waiver_max_days']}-day waiver cap")
        subject_label = f"{rule}:{subject_type}:{subject_id}"
        if problems:
            findings.add("waiver-invalid", "export", subject_label,
                         "invalid waiver: " + "; ".join(problems),
                         evidence={
                             "rule": rule if isinstance(rule, str) else None,
                             "unknown_fields": unknown,
                             "subject_id": subject_id
                             if isinstance(subject_id, str) else None})
            continue
        matched = None
        for i, finding in enumerate(findings.items):
            if i in used or finding["waived"]:
                continue
            if finding["rule"] == rule \
                    and finding["subject_type"] == subject_type \
                    and finding["subject_id"] == subject_id:
                matched = i
                break
        if matched is None:
            findings.add("waiver-unused", "export", subject_label,
                         f"waiver for {rule} on {subject_type} {subject_id} matches no finding")
        else:
            used.add(matched)
            findings.items[matched]["waived"] = True
            findings.items[matched]["waiver"] = {
                "reason": reason, "requested_by": requested,
                "approved_by": approved, "expires_on": expires_raw}


def remediation_plan(items):
    priority = {rule: i for i, rule in enumerate(RULES)}
    grouped = {}
    for f in items:
        if f["waived"]:
            continue
        key = (f["severity"], f["rule"])
        grouped.setdefault(key, []).append(f)
    plan = []
    for (severity, rule), group in sorted(
            grouped.items(),
            key=lambda kv: (0 if kv[0][0] == "fail" else 1,
                            priority.get(kv[0][1], 999), kv[0][1])):
        plan.append({
            "severity": severity,
            "rule": rule,
            "count": len(group),
            "subjects": [f"{f['subject_type']}:{f['subject_id']}"
                         for f in group[:5]],
            "action": RULES[rule][3],
        })
    return plan


# --------------------------------------------------------------------------
# Fingerprint (canonical, order-insensitive where order is not semantic)
# --------------------------------------------------------------------------
def _canonical(value, key=None):
    if isinstance(value, dict):
        return {k: _canonical(v, k) for k, v in sorted(value.items())}
    if isinstance(value, list):
        items = [_canonical(v) for v in value]
        if key == "waivers":
            # Waiver order is not semantic.
            return sorted(items,
                          key=lambda v: json.dumps(v, sort_keys=True,
                                                   ensure_ascii=False,
                                                   default=str))
        # Retrieved order is rank order: semantic, never sorted.
        if key in ("retrieved", "k_values", "citations", "contains_query_ids",
                   "gold_for_query_ids"):
            return sorted(items, key=lambda v: json.dumps(v, sort_keys=True)) \
                if key != "retrieved" else items
        # Collections keyed by an id sort by that id; other lists keep order.
        id_keys = ("query_id", "chunk_id", "claim_id")
        if items and all(isinstance(v, dict) for v in items):
            for id_key in id_keys:
                if all(id_key in v for v in items):
                    return sorted(items, key=lambda v: str(v[id_key]))
        return items
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and abs(value) > MAX_ABS_INT:
        # Hostile magnitude: fingerprint by sign+size, never format it.
        return {"__huge_int__": [1 if value > 0 else -1,
                                 value.bit_length()]}
    if isinstance(value, float):
        if not math.isfinite(value):
            return {"__non_finite__": str(value)}
        if value == int(value) and abs(value) < 1e15:
            return int(value)
    return value


def fingerprint(raw_export, effective_policy, attempted_policy,
                baseline_export_raw=None):
    export_part = {k: v for k, v in raw_export.items()
                   if k not in ("generated_at", "policy")} \
        if isinstance(raw_export, dict) else raw_export
    payload = {
        "export": _canonical(export_part),
        "effective_policy": _canonical(
            {k: v for k, v in effective_policy.items()}),
        "attempted_policy": _canonical(
            {k: v for k, v in attempted_policy.items()}),
    }
    if baseline_export_raw is not None:
        # An external --baseline export is part of the gated evidence;
        # swapping it must change the fingerprint. (An embedded
        # baseline is already inside the export part.)
        base_part = {k: v for k, v in baseline_export_raw.items()
                     if k not in ("generated_at", "policy")} \
            if isinstance(baseline_export_raw, dict) else baseline_export_raw
        payload["baseline_export"] = _canonical(base_part)
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(
        blob.encode("utf-8", "surrogatepass")).hexdigest()


# --------------------------------------------------------------------------
# Masking (shareable report)
#
# Structural, single-pass: every exporter free-form token that can reach
# the report is collected up front (ids, hashes, segment values, chunk
# metadata origin/source and id lists, embedding model/version strings
# of any length, baseline label + baseline query/chunk ids including a
# --baseline export, unknown field names from schema/policy/waiver
# findings, invalid waiver rules, waiver people/reasons/subjects), then
# each report string is scrubbed in ONE atom scan with dict lookups.
# The previous regex-per-identifier scrub was quadratic (2000 queries
# took minutes); this is linear in report size.
# --------------------------------------------------------------------------
KNOWN_FIELD_NAMES = (
    TOP_FIELDS | INDEX_FIELDS | CORPUS_FIELDS | CHUNK_FIELDS
    | CHUNK_METADATA_FIELDS | EMBEDDING_FIELDS | QUERY_FIELDS
    | RELEVANT_FIELDS | RETRIEVED_FIELDS | ANSWER_FIELDS | CLAIM_FIELDS
    | BASELINE_FIELDS | BASELINE_RESULT_FIELDS | DECLARED_FIELDS
    | WAIVER_FIELDS | set(DEFAULT_POLICY))
STRUCTURAL_SUBJECT_RE = re.compile(
    r"^(latency_p50_ms|latency_p95_ms|cost_per_query_usd|total_cost_usd|"
    r"mrr|map|empty_result_rate|citation_coverage|export|corpus|baseline|"
    r"index|embedded|(recall|precision|hit_rate|ndcg)@\d+)$")
STRUCTURAL_WORDS = {
    "query", "queries", "chunk", "chunks", "claim", "claims", "doc",
    "segment", "index", "corpus", "export", "metric", "baseline",
    "policy", "language", "source", "intent", "recall", "ndcg",
    "latency", "cost", "the", "and", "for", "with", "not", "are",
}


def _is_structural_subject(value):
    return (value in KNOWN_FIELD_NAMES
            or bool(STRUCTURAL_SUBJECT_RE.match(value)))


def collect_identifiers(data, policy, baseline=None, findings_items=None):
    ids = {"query": set(), "chunk": set(), "doc": set(), "claim": set(),
           "segment": set(), "index": set(), "other": set(),
           "segment_value": {}}
    for c in data["corpus"]["chunks"]:
        ids["chunk"].add(c["chunk_id"])
        if c["doc_id"]:
            ids["doc"].add(c["doc_id"])
        for key in ("content_hash", "normalized_hash", "source"):
            if c[key]:
                ids["other"].add(c[key])
        origin = c["metadata"]["origin"]
        if origin and not is_corpus_origin(origin):
            ids["other"].add(origin)
        ids["query"].update(c["metadata"]["contains_query_ids"])
        ids["query"].update(c["metadata"]["gold_for_query_ids"])
    for q in data["queries"]:
        ids["query"].add(q["query_id"])
        ids["chunk"].update(q["relevant"].keys())
        ids["chunk"].update(r["chunk_id"] for r in q["retrieved"])
        for dim in SEGMENT_DIMENSIONS:
            composite = f"{dim}={q[dim]}"
            ids["segment"].add(composite)
            ids["segment_value"].setdefault(q[dim], composite)
        for claim in q["claims"] or []:
            ids["claim"].add(claim["claim_id"])
            ids["chunk"].update(claim["citations"])
        for value in (q["text_hash"], q["embedding_model"],
                      q["embedding_version"]):
            if value:
                ids["other"].add(value)
    effective_baseline = baseline if baseline is not None \
        else data["baseline"]
    if effective_baseline:
        ids["other"].add(effective_baseline["label"])
        for qid, result in effective_baseline["results"].items():
            ids["query"].add(qid)
            ids["chunk"].update(result["retrieved_ids"])
            if result["relevant"]:
                ids["chunk"].update(result["relevant"].keys())
    ids["index"].add(data["index"]["index_id"])
    for value in (data["index"]["corpus_version"], data["corpus"]["version"],
                  data["index"]["embedding_model"],
                  data["index"]["embedding_version"],
                  data["query_embedding"]["model"],
                  data["query_embedding"]["version"],
                  data["environment"]):
        if value:
            ids["other"].add(value)
    for waiver in policy.get("waivers") or []:
        if not isinstance(waiver, dict):
            continue
        for key in waiver:
            if key not in WAIVER_FIELDS and isinstance(key, str):
                ids["other"].add(key)
        rule = waiver.get("rule")
        if isinstance(rule, str) and rule not in RULES:
            ids["other"].add(rule)
        subject_id = waiver.get("subject_id")
        if isinstance(subject_id, str) and subject_id \
                and not _is_structural_subject(subject_id):
            ids["other"].add(subject_id)
        for key in ("requested_by", "approved_by", "reason"):
            if isinstance(waiver.get(key), str):
                ids["other"].add(waiver[key])
    for finding in findings_items or []:
        evidence = finding.get("evidence", {})
        field = evidence.get("field")
        if isinstance(field, str) and field not in KNOWN_FIELD_NAMES:
            ids["other"].add(field)
        for name in evidence.get("unknown_fields") or []:
            if isinstance(name, str):
                ids["other"].add(name)
        rule = evidence.get("rule")
        if isinstance(rule, str) and rule not in RULES:
            ids["other"].add(rule)
        for cid in (evidence.get("chunk_ids") or []) \
                + (evidence.get("unknown_chunk_ids") or []):
            if isinstance(cid, str):
                ids["chunk"].add(cid)
        for qid in (evidence.get("only_candidate") or []) \
                + (evidence.get("only_baseline") or []):
            if isinstance(qid, str):
                ids["query"].add(qid)
        subject_type = finding.get("subject_type")
        subject_id = finding.get("subject_id")
        if isinstance(subject_id, str) and subject_id:
            if subject_type == "query":
                ids["query"].add(subject_id)
            elif subject_type == "corpus" and subject_id != "corpus":
                ids["chunk"].add(subject_id)
            elif subject_type == "baseline" and subject_id != "baseline":
                ids["query"].add(subject_id)
            elif subject_type == "index" and subject_id != "index":
                ids["index"].add(subject_id)
            elif subject_type == "segment":
                composite = re.sub(r":(recall|ndcg)$", "", subject_id)
                ids["segment"].add(composite)
                if "=" in composite:
                    ids["segment_value"].setdefault(
                        composite.split("=", 1)[1], composite)
            elif not _is_structural_subject(subject_id) \
                    and ":" not in subject_id:
                ids["other"].add(subject_id)
    out = {k: sorted(v) for k, v in ids.items() if k != "segment_value"}
    out["segment_value"] = dict(ids["segment_value"])
    return out


_ATOM_RE = re.compile(r"\w+|[^\w\s]+|\s+", re.UNICODE)


def mask_report(report):
    identifiers = report.pop("_identifiers", {})
    pseudonyms = {}
    for kind in ("query", "chunk", "doc", "claim", "segment", "index"):
        for i, value in enumerate(identifiers.get(kind, []), start=1):
            if value and value not in pseudonyms:
                pseudonyms[value] = f"{kind}-{i}"
    for bare, composite in (identifiers.get("segment_value")
                            or {}).items():
        if bare and composite in pseudonyms:
            pseudonyms.setdefault(bare, pseudonyms[composite])
    for value in identifiers.get("other", []):
        # No length floor: a single-character model/version/environment
        # is still an exporter token and must not survive masking.
        if value and value not in pseudonyms:
            pseudonyms[value] = "<redacted-value>"
    # Identifiers containing whitespace can only be matched whole or by
    # their word components; register components (minus structural
    # words) so 'embed x' cannot leak as two innocent-looking tokens.
    for value, pseudo in list(pseudonyms.items()):
        if any(c.isspace() for c in value):
            for word in re.split(r"[^\w]+", value, flags=re.UNICODE):
                if word and word.casefold() not in STRUCTURAL_WORDS:
                    pseudonyms.setdefault(word, pseudo)
    # Messages embed identifiers via repr (!r, list reprs), which
    # escapes backslashes, quotes and control characters: a field
    # named 'secret\field' reaches the message as 'secret\\field'.
    # Register the repr-escaped form of every identifier under the
    # same pseudonym so the escaped variant cannot leak either.
    for value, pseudo in list(pseudonyms.items()):
        escaped = repr(value)[1:-1]
        if escaped != value:
            pseudonyms.setdefault(escaped, pseudo)
    # First-atom index bounds the join attempts per position: only
    # candidate lengths sharing the first atom are ever materialized.
    first_atom_lengths = {}
    for value in pseudonyms:
        atoms = _ATOM_RE.findall(value)
        if atoms:
            first_atom_lengths.setdefault(atoms[0], set()).add(len(value))

    def scrub_text(text):
        if text in pseudonyms:
            return pseudonyms[text]
        atoms = _ATOM_RE.findall(text)
        if not atoms:
            return text
        out = []
        i = 0
        while i < len(atoms):
            atom = atoms[i]
            lengths = first_atom_lengths.get(atom)
            if lengths is None:
                out.append(atom)
                i += 1
                continue
            # Greedy longest join of consecutive atoms (handles ids
            # with '.', '-', '=', ':' or spaces embedded in messages).
            # No atom-count cap: a dotted id with 20 segments is 39
            # atoms and must still match whole. The join is bounded
            # by the longest candidate length for this first atom,
            # and a joined string is only built at candidate lengths.
            max_len = max(lengths)
            best_end = None
            best_value = None
            joined_len = 0
            j = i
            while j < len(atoms):
                joined_len += len(atoms[j])
                if joined_len > max_len:
                    break
                if joined_len in lengths:
                    joined = "".join(atoms[i:j + 1])
                    if joined in pseudonyms:
                        best_end = j
                        best_value = joined
                j += 1
            if best_end is None:
                out.append(atom)
                i += 1
            else:
                out.append(pseudonyms[best_value])
                i = best_end + 1
        return "".join(out)

    # Segment slice keys become type-scoped pseudonyms so distinct
    # slices never collide into one redacted key.
    segments = report.get("segments")
    if isinstance(segments, dict):
        for dim, slices in segments.items():
            if isinstance(slices, dict):
                report["segments"][dim] = {
                    pseudonyms.get(f"{dim}={value}", "<redacted-value>"): entry
                    for value, entry in slices.items()}

    exempt_keys = {"action", "significance_note", "tool", "verdict",
                   "policy_source", "rule", "severity", "subject_type",
                   "as_of", "generated_at", "version", "sign_test_method",
                   "sign_test_p_display", "p_approx_display"}

    def scrub(value, key=None):
        if isinstance(value, dict):
            return {scrub_text(k) if isinstance(k, str) else k: scrub(v, k)
                    for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v, key) for v in value]
        if isinstance(value, str):
            if value in pseudonyms:
                return pseudonyms[value]
            if key in exempt_keys:
                return value
            return scrub_text(value)
        return value

    masked = scrub(report)
    masked["fingerprint"] = "masked"
    masked["environment"] = "<redacted-value>"
    if isinstance(masked.get("index"), dict):
        for key in ("corpus_version", "embedding_model", "embedding_version"):
            if masked["index"].get(key) is not None:
                masked["index"][key] = "<redacted-value>"
    if isinstance(masked.get("corpus"), dict) \
            and masked["corpus"].get("version") is not None:
        masked["corpus"]["version"] = "<redacted-value>"
    if isinstance(masked.get("regression"), dict) \
            and masked["regression"].get("label") is not None:
        masked["regression"]["label"] = "<redacted-value>"
    for finding in masked.get("findings", []):
        waiver = finding.get("waiver")
        if waiver:
            waiver["reason"] = "<redacted-value>"
            waiver["requested_by"] = "<redacted-value>"
            waiver["approved_by"] = "<redacted-value>"
    return masked


# --------------------------------------------------------------------------
# Input loading (hostile-input safe)
# --------------------------------------------------------------------------
def _reject_constant(name):
    raise InputError(f"non-finite number {name} is not allowed in JSON input")


def _check_finite_and_depth(value, depth=0):
    if depth > MAX_DEPTH:
        raise InputError(f"JSON nesting exceeds {MAX_DEPTH} levels")
    if isinstance(value, float) and not math.isfinite(value):
        raise InputError("non-finite numbers are not allowed in JSON input")
    if isinstance(value, int) and not isinstance(value, bool) \
            and abs(value) > MAX_ABS_INT:
        raise InputError(
            f"integer magnitude exceeds the {MAX_ABS_INT} plausibility cap")
    if isinstance(value, str):
        if any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise InputError("lone surrogates are not allowed in JSON input")
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_finite_and_depth(k, depth + 1)
            _check_finite_and_depth(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _check_finite_and_depth(v, depth + 1)


def load_json_file(path, label, redact_keys=False):
    try:
        raw_bytes = Path(path).read_bytes()
    except OSError as exc:
        raise InputError(f"cannot read {label} file: {exc.strerror or exc}")
    if len(raw_bytes) > MAX_FILE_BYTES:
        raise InputError(f"{label} file exceeds the 5 MB cap")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError(f"{label} file is not valid UTF-8")
    def no_duplicates(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                shown = "<redacted-value>" if redact_keys else repr(k)
                raise InputError(f"duplicate JSON key {shown} in {label} file")
            obj[k] = v
        return obj
    def parse_int(text_int):
        # A 5001-digit integer must be a clean input error, not the
        # interpreter's int-max-str-digits ValueError as a traceback.
        digits = text_int.lstrip("-").lstrip("0") or "0"
        if len(digits) > MAX_INT_DIGITS:
            raise InputError(
                f"integer with {len(digits)} digits in {label} file "
                f"exceeds the {MAX_INT_DIGITS}-digit plausibility cap")
        return int(text_int)
    try:
        value = json.loads(text, object_pairs_hook=no_duplicates,
                           parse_constant=_reject_constant,
                           parse_int=parse_int)
    except InputError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise InputError(f"{label} file is not valid JSON: {exc}")
    _check_finite_and_depth(value)
    return value


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------
def render_text(report):
    lines = []
    lines.append(f"RAG Retrieval Quality Gate — {report['verdict']}")
    lines.append(f"as-of: {report['as_of']} · generated_at: {report['generated_at']}"
                 f" · environment: {report['environment']}"
                 f" · policy source: {report['policy_source']}"
                 f" · fingerprint: {report['fingerprint']}")
    s = report["summary"]
    lines.append(f"checks run: {s['checks_run']} · skipped: "
                 f"{sum(s['skipped_checks'].values())} {s['skipped_checks'] or ''}")
    lines.append(f"failures: {s['failures']} · warnings: {s['warnings']}"
                 f" · waived: {s['waived']} · queries: {s['queries']}"
                 f" · chunks: {s['chunks']}")
    m = report["metrics"]
    lines.append("")
    lines.append(f"Metrics (primary k={report['primary_k']}; eligible "
                 f"{m['eligible_queries']}/{m['queries']} queries have relevant chunks)")
    for k in report["k_values"]:
        pk = m["per_k"][str(k)]
        lines.append(
            f"- k={k}: recall macro {pk['recall_macro']} micro {pk['recall_micro']}"
            f" · precision macro {pk['precision_macro']} micro {pk['precision_micro']}"
            f" · precision@returned {pk['precision_at_returned_macro']}"
            f" · hit-rate {pk['hit_rate']} · nDCG {pk['ndcg_macro']}")
    lines.append(f"- MRR {m['mrr']} · MAP {m['map']} (denominator "
                 f"{m['mrr_denominator']} eligible queries)")
    lines.append(f"- empty-result rate {m['empty_result_rate']} "
                 f"({m['empty_results']}/{m['queries']})")
    c = report["citations"]
    lines.append(f"- citation coverage {c['coverage']} "
                 f"({c['cited_claims']}/{c['claims']} claims; claims on "
                 f"{c['queries_with_claims']}/{c['queries']} queries)"
                 f" · fabricated citations {c['fabricated_citations']}")
    lat, cost = report["latency"], report["cost"]
    lines.append(f"- latency p50 {lat['p50_ms']}ms p95 {lat['p95_ms']}ms "
                 f"({lat['queries_with_latency']}/{lat['queries']} queries)"
                 f" · mean cost/query ${cost['mean_usd']} "
                 f"({cost['queries_with_cost']}/{cost['queries']} queries)")
    lines.append("")
    lines.append("Segments (recall@primary / nDCG@primary, eligible queries)")
    for dim in SEGMENT_DIMENSIONS:
        for value, entry in report["segments"][dim].items():
            lines.append(f"- {dim}={value}: recall {entry['recall_at_primary']}"
                         f" · nDCG {entry['ndcg_at_primary']}"
                         f" · hit {entry['hit_rate_at_primary']}"
                         f" · eligible {entry['eligible_queries']}/{entry['queries']}")
    if report["regression"]:
        r = report["regression"]
        lines.append("")
        lines.append(f"Regression vs baseline {r['label']!r}: "
                     f"{r['paired_queries']} paired queries")
        for name, entry in r["per_metric"].items():
            if entry.get("paired_denominator"):
                lines.append(f"- {name}: mean delta {entry['mean_delta']}"
                             f" · wins {entry['wins']} losses {entry['losses']}"
                             f" ties {entry['ties']}"
                             f" · sign-test p {entry['sign_test_p']}"
                             f" · significance claimed: {entry['significance_claimed']}")
    lines.append("")
    lines.append("Findings")
    if not report["findings"]:
        lines.append("- none")
    for f in report["findings"]:
        mark = " (waived)" if f["waived"] else ""
        lines.append(f"- [{f['severity']}] {f['rule']} "
                     f"{f['subject_type']}:{f['subject_id']}{mark} — {f['message']}")
    lines.append("")
    lines.append("Remediation plan (failures first)")
    if not report["remediation"]:
        lines.append("- Nothing to remediate.")
    for step in report["remediation"]:
        lines.append(f"- [{step['severity']}] {step['rule']} x{step['count']}"
                     f" ({', '.join(step['subjects'])}): {step['action']}")
    return "\n".join(lines) + "\n"


def render_md(report):
    lines = [f"# RAG Retrieval Quality Gate — {report['verdict']}", ""]
    s = report["summary"]
    lines.append(f"- as-of: {report['as_of']} · generated_at: {report['generated_at']}"
                 f" · environment: {report['environment']}"
                 f" · policy source: {report['policy_source']}"
                 f" · fingerprint: {report['fingerprint']}")
    lines.append(f"- checks run: {s['checks_run']} · skipped: "
                 f"{sum(s['skipped_checks'].values())}")
    lines.append(f"- failures: {s['failures']} · warnings: {s['warnings']}"
                 f" · waived: {s['waived']}")
    lines.append("")
    lines.append("## Metrics (honest denominators)")
    lines.append("")
    lines.append("| k | recall macro | recall micro | precision macro | "
                 "precision micro | hit-rate | nDCG | eligible |")
    lines.append("|---|---|---|---|---|---|---|---|")
    m = report["metrics"]
    for k in report["k_values"]:
        pk = m["per_k"][str(k)]
        lines.append(f"| {k} | {pk['recall_macro']} | {pk['recall_micro']} | "
                     f"{pk['precision_macro']} | {pk['precision_micro']} | "
                     f"{pk['hit_rate']} | {pk['ndcg_macro']} | "
                     f"{pk['eligible_denominator']}/{pk['all_queries_denominator']} |")
    lines.append("")
    lines.append(f"MRR {m['mrr']} · MAP {m['map']} · empty-result rate "
                 f"{m['empty_result_rate']} · citation coverage "
                 f"{report['citations']['coverage']} · latency p50 "
                 f"{report['latency']['p50_ms']}ms p95 "
                 f"{report['latency']['p95_ms']}ms · mean cost/query "
                 f"${report['cost']['mean_usd']}")
    lines.append("")
    lines.append("## Findings")
    lines.append("")
    lines.append("| severity | rule | subject | waived | message |")
    lines.append("|---|---|---|---|---|")
    for f in report["findings"]:
        msg = f["message"].replace("|", "\\|")
        lines.append(f"| {f['severity']} | {f['rule']} | "
                     f"{f['subject_type']}:{f['subject_id']} | "
                     f"{'yes' if f['waived'] else 'no'} | {msg} |")
    lines.append("")
    lines.append("## Remediation plan")
    lines.append("")
    if not report["remediation"]:
        lines.append("- Nothing to remediate.")
    for step in report["remediation"]:
        lines.append(f"- [{step['severity']}] **{step['rule']}** x{step['count']}: "
                     f"{step['action']}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def build_parser():
    parser = argparse.ArgumentParser(
        prog="rag_guard.py",
        description="Offline RAG retrieval quality gate over a JSON export.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="gate an export")
    check.add_argument("export")
    check.add_argument("--policy")
    check.add_argument("--baseline", help="baseline export JSON to compare against")
    check.add_argument("--now", help="ISO-8601 with UTC offset (default: now)")
    check.add_argument("--format", choices=("text", "json", "md"), default="text")
    check.add_argument("--masked", action="store_true",
                       help="pseudonymize identifiers for sharing")
    fp = sub.add_parser("fingerprint", help="print the canonical fingerprint")
    fp.add_argument("export")
    fp.add_argument("--policy")
    fp.add_argument("--masked", action="store_true")
    ex = sub.add_parser("explain", help="explain a rule")
    ex.add_argument("rule")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "explain":
            rule = args.rule.strip().lower()
            if rule not in RULES:
                print(f"error: unknown rule {args.rule!r}; known rules: "
                      + ", ".join(sorted(RULES)), file=sys.stderr)
                return 2
            severity, integrity, title, action = RULES[rule]
            print(f"{rule}: {title}")
            print(f"default severity: {severity} · integrity (unwaivable): "
                  f"{'yes' if integrity else 'no'}")
            print(f"remediation: {action}")
            return 0
        raw_export = load_json_file(args.export, "export",
                                    redact_keys=args.masked)
        if not isinstance(raw_export, dict):
            raise InputError("export top level must be a JSON object")
        policy_raw = load_json_file(args.policy, "policy",
                                    redact_keys=args.masked) \
            if args.policy else None
        if policy_raw is not None and not isinstance(policy_raw, dict):
            raise InputError("policy file must contain a JSON object")
        if args.command == "fingerprint":
            findings = Findings()
            data = normalize_export(raw_export, findings)
            embedded = data["embedded_policy"] \
                if isinstance(data["embedded_policy"], dict) else None
            policy, attempted, _ = resolve_policy(
                embedded, policy_raw, findings,
                redact_unknown_fields=args.masked)
            print("masked" if args.masked
                  else fingerprint(raw_export, policy, attempted))
            return 0
        now = datetime.now(timezone.utc)
        if args.now:
            now = parse_timestamp(args.now)
            if now is None:
                raise InputError("--now must be ISO-8601 with a UTC offset")
        baseline_raw = load_json_file(args.baseline, "baseline",
                                      redact_keys=args.masked) \
            if args.baseline else None
        report = evaluate(raw_export, policy_file_raw=policy_raw,
                          baseline_export_raw=baseline_raw, now=now,
                          redact_unknown_policy_fields=args.masked)
        if args.masked:
            report = mask_report(report)
        else:
            report.pop("_identifiers", None)
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False))
        elif args.format == "md":
            print(render_md(report), end="")
        else:
            print(render_text(report), end="")
        return 0 if report["verdict"] == "PASS" else 1
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
