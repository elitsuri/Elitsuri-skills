"""Tests for the RAG Retrieval Quality Gate.

Metric expectations are hand-computed from the definitions in
docs/protocol.md, not copied from the implementation's output.
"""

import copy
import importlib.util
import json
import math
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "rag_guard", ROOT / "scripts" / "rag_guard.py")
rag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rag)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def make_query(i, **overrides):
    q = {
        "query_id": f"q{i:02d}",
        "language": "en", "source": "docs", "intent": "howto",
        "relevant": [{"chunk_id": f"c{i:02d}a", "grade": 3},
                     {"chunk_id": f"c{i:02d}b", "grade": 2}],
        "retrieved": [
            {"chunk_id": f"c{i:02d}a", "score": 0.95, "rank": 1},
            {"chunk_id": f"c{i:02d}b", "score": 0.88, "rank": 2},
            {"chunk_id": "d01", "score": 0.5, "rank": 3},
            {"chunk_id": "d02", "score": 0.4, "rank": 4},
            {"chunk_id": "d03", "score": 0.3, "rank": 5},
        ],
        "answer": {"claims": [
            {"claim_id": f"q{i:02d}-claim1", "citations": [f"c{i:02d}a"]}]},
        "latency_ms": 300,
        "cost_usd": 0.01,
    }
    q.update(overrides)
    return q


def make_export(n=12, **overrides):
    chunks = []
    for i in range(1, n + 1):
        for suffix in ("a", "b"):
            cid = f"c{i:02d}{suffix}"
            chunks.append({"chunk_id": cid, "doc_id": f"doc{i:02d}",
                           "content_hash": f"hash-{cid}",
                           "normalized_hash": f"norm-{cid}"})
    for j in range(1, 4):
        chunks.append({"chunk_id": f"d{j:02d}", "doc_id": "doc-distractor",
                       "content_hash": f"hash-d{j:02d}",
                       "normalized_hash": f"norm-d{j:02d}"})
    export = {
        "generated_at": "2026-12-20T10:00:00Z",
        "environment": "prod",
        "index": {"index_id": "idx-main", "corpus_version": "v7",
                  "embedding_model": "embed-x", "embedding_version": "2.1",
                  "built_at": "2026-12-19T08:00:00Z",
                  "chunk_count": len(chunks)},
        "corpus": {"version": "v7", "updated_at": "2026-12-18T08:00:00Z",
                   "chunk_count": len(chunks), "chunks": chunks},
        "query_embedding": {"model": "embed-x", "version": "2.1"},
        "queries": [make_query(i) for i in range(1, n + 1)],
        "policy": {"small_sample_warn_below": 10, "waivers": []},
    }
    export.update(overrides)
    return export


def run(export, **kwargs):
    kwargs.setdefault("now", NOW)
    return rag.evaluate(export, **kwargs)


def rules(report):
    return {f["rule"] for f in report["findings"]}


def find(report, rule):
    return [f for f in report["findings"] if f["rule"] == rule]


# ---------------------------------------------------------------------------
class TestMetricMath(unittest.TestCase):
    # relevant: a=3, b=2, c=1, d=0 (judged non-relevant); retrieved x,a,c,b
    REL = {"a": 3, "b": 2, "c": 1, "d": 0}
    RET = ["x", "a", "c", "b"]

    def test_recall_at_2(self):
        self.assertAlmostEqual(rag.recall_at_k(self.RET, self.REL, 2), 1 / 3)

    def test_recall_at_4(self):
        self.assertAlmostEqual(rag.recall_at_k(self.RET, self.REL, 4), 1.0)

    def test_recall_k_beyond_list(self):
        self.assertAlmostEqual(rag.recall_at_k(self.RET, self.REL, 100), 1.0)

    def test_precision_denominator_is_k(self):
        self.assertAlmostEqual(rag.precision_at_k(self.RET, self.REL, 2), 0.5)
        self.assertAlmostEqual(rag.precision_at_k(self.RET, self.REL, 10), 0.3)

    def test_precision_at_returned(self):
        self.assertAlmostEqual(
            rag.precision_at_returned(self.RET, self.REL, 10), 0.75)

    def test_precision_at_returned_empty(self):
        self.assertIsNone(rag.precision_at_returned([], self.REL, 5))

    def test_hit_rate(self):
        self.assertEqual(rag.hit_at_k(self.RET, self.REL, 1), 0.0)
        self.assertEqual(rag.hit_at_k(self.RET, self.REL, 2), 1.0)

    def test_reciprocal_rank(self):
        self.assertAlmostEqual(rag.reciprocal_rank(self.RET, self.REL), 0.5)

    def test_reciprocal_rank_none(self):
        self.assertEqual(rag.reciprocal_rank(["x", "y"], self.REL), 0.0)

    def test_average_precision_hand_computed(self):
        # hits at ranks 2,3,4: precisions 1/2, 2/3, 3/4; AP = mean over 3 relevant
        expected = (1 / 2 + 2 / 3 + 3 / 4) / 3
        self.assertAlmostEqual(
            rag.average_precision(self.RET, self.REL), expected)

    def test_dcg_graded_gains(self):
        # a(grade3,gain7)@2, c(grade1,gain1)@3, b(grade2,gain3)@4
        expected = 7 / math.log2(3) + 1 / math.log2(4) + 3 / math.log2(5)
        self.assertAlmostEqual(rag.dcg_at_k(self.RET, self.REL, 4), expected)

    def test_ideal_dcg(self):
        expected = 7 / math.log2(2) + 3 / math.log2(3) + 1 / math.log2(4)
        self.assertAlmostEqual(rag.ideal_dcg_at_k(self.REL, 4), expected)

    def test_ndcg_hand_computed(self):
        dcg = 7 / math.log2(3) + 1 / math.log2(4) + 3 / math.log2(5)
        ideal = 7 + 3 / math.log2(3) + 1 / math.log2(4)
        self.assertAlmostEqual(rag.ndcg_at_k(self.RET, self.REL, 4),
                               dcg / ideal)
        self.assertAlmostEqual(rag.ndcg_at_k(self.RET, self.REL, 4),
                               0.6610, places=3)

    def test_ndcg_perfect_ranking_is_one(self):
        self.assertAlmostEqual(
            rag.ndcg_at_k(["a", "b", "c"], self.REL, 3), 1.0)

    def test_ndcg_grade_order_matters(self):
        # Same relevant set, worse grade order -> lower nDCG, same recall.
        good = rag.ndcg_at_k(["a", "b", "c"], self.REL, 3)
        bad = rag.ndcg_at_k(["c", "b", "a"], self.REL, 3)
        self.assertLess(bad, good)
        self.assertEqual(rag.recall_at_k(["c", "b", "a"], self.REL, 3),
                         rag.recall_at_k(["a", "b", "c"], self.REL, 3))

    def test_no_relevant_recall_undefined(self):
        self.assertIsNone(rag.recall_at_k(["x"], {"x": 0}, 5))
        self.assertIsNone(rag.recall_at_k(["x"], {}, 5))

    def test_no_relevant_hit_and_ndcg_undefined(self):
        self.assertIsNone(rag.hit_at_k(["x"], {}, 5))
        self.assertIsNone(rag.ndcg_at_k(["x"], {"x": 0}, 5))
        self.assertIsNone(rag.average_precision(["x"], {}))

    def test_no_relevant_precision_is_zero(self):
        self.assertEqual(rag.precision_at_k(["x", "y"], {}, 5), 0.0)

    def test_grade_zero_is_not_relevant(self):
        self.assertEqual(rag.recall_at_k(["d"], self.REL, 1), 0.0)
        self.assertEqual(rag.dcg_at_k(["d"], self.REL, 1), 0.0)

    def test_duplicate_retrieved_counts_once(self):
        self.assertAlmostEqual(rag.recall_at_k(["a", "a", "a"], self.REL, 3),
                               1 / 3)
        self.assertAlmostEqual(rag.precision_at_k(["a", "a"], self.REL, 2),
                               0.5)

    def test_duplicate_does_not_double_dcg(self):
        self.assertAlmostEqual(rag.dcg_at_k(["a", "a"], self.REL, 2), 7.0)

    def test_empty_retrieved(self):
        self.assertEqual(rag.recall_at_k([], self.REL, 5), 0.0)
        self.assertEqual(rag.precision_at_k([], self.REL, 5), 0.0)
        self.assertEqual(rag.hit_at_k([], self.REL, 5), 0.0)
        self.assertEqual(rag.ndcg_at_k([], self.REL, 5), 0.0)

    def test_k_one(self):
        self.assertAlmostEqual(rag.recall_at_k(["a", "b"], self.REL, 1), 1 / 3)
        self.assertEqual(rag.precision_at_k(["a", "b"], self.REL, 1), 1.0)

    def test_sign_test_9_1(self):
        # 2*(C(10,0)+C(10,1))/2^10 = 22/1024
        self.assertAlmostEqual(rag.sign_test_p(9, 1), 22 / 1024)

    def test_sign_test_even_split_is_one(self):
        self.assertEqual(rag.sign_test_p(5, 5), 1.0)

    def test_sign_test_no_pairs(self):
        self.assertIsNone(rag.sign_test_p(0, 0))

    def test_sign_test_all_wins(self):
        self.assertAlmostEqual(rag.sign_test_p(12, 0), 2 / 4096)

    def test_wilcoxon_all_positive(self):
        w = rag.wilcoxon_signed_rank([0.1, 0.2, 0.3, 0.4, 0.5])
        self.assertEqual(w["w_plus"], 15)
        self.assertEqual(w["w_minus"], 0)
        self.assertEqual(w["w"], 0)
        self.assertLess(w["p_approx"], 0.1)

    def test_wilcoxon_ties_averaged(self):
        w = rag.wilcoxon_signed_rank([0.1, -0.1, 0.2])
        # |0.1| pair shares ranks 1,2 -> 1.5 each; 0.2 gets rank 3
        self.assertEqual(w["w_plus"], 4.5)
        self.assertEqual(w["w_minus"], 1.5)

    def test_wilcoxon_zeros_dropped(self):
        self.assertIsNone(rag.wilcoxon_signed_rank([0.0, 0.0]))
        w = rag.wilcoxon_signed_rank([0.0, 0.5])
        self.assertEqual(w["n_nonzero"], 1)

    def test_percentile_nearest_rank(self):
        values = list(range(1, 101))
        self.assertEqual(rag.percentile_nearest_rank(values, 50), 50)
        self.assertEqual(rag.percentile_nearest_rank(values, 95), 95)
        self.assertEqual(rag.percentile_nearest_rank(values, 99), 99)
        self.assertIsNone(rag.percentile_nearest_rank([], 50))


class TestAggregates(unittest.TestCase):
    def normalized(self, specs):
        return [{"query_id": qid, "relevant": rel,
                 "retrieved": [{"chunk_id": c} for c in ret]}
                for qid, rel, ret in specs]

    def test_macro_vs_micro_recall(self):
        # q1: 1/1 relevant found; q2: 0/3 -> macro 0.5, micro 1/4
        agg = rag.aggregate_metrics(self.normalized([
            ("q1", {"a": 1}, ["a"]),
            ("q2", {"b": 1, "c": 1, "d": 1}, ["x"]),
        ]), [5])
        self.assertEqual(agg["per_k"]["5"]["recall_macro"], 0.5)
        self.assertEqual(agg["per_k"]["5"]["recall_micro"], 0.25)

    def test_eligible_denominator_excludes_no_relevant(self):
        agg = rag.aggregate_metrics(self.normalized([
            ("q1", {"a": 1}, ["a"]),
            ("q2", {}, ["x"]),
        ]), [5])
        self.assertEqual(agg["eligible_queries"], 1)
        self.assertEqual(agg["queries_without_relevant"], 1)
        self.assertEqual(agg["per_k"]["5"]["recall_macro"], 1.0)
        # precision denominator is all queries
        self.assertEqual(agg["per_k"]["5"]["all_queries_denominator"], 2)

    def test_mrr_map_aggregates(self):
        agg = rag.aggregate_metrics(self.normalized([
            ("q1", {"a": 1}, ["a"]),          # RR 1, AP 1
            ("q2", {"b": 1}, ["x", "b"]),     # RR 1/2, AP 1/2
        ]), [5])
        self.assertEqual(agg["mrr"], 0.75)
        self.assertEqual(agg["map"], 0.75)

    def test_empty_result_rate(self):
        agg = rag.aggregate_metrics(self.normalized([
            ("q1", {"a": 1}, []), ("q2", {"b": 1}, ["b"]),
            ("q3", {"c": 1}, ["c"]), ("q4", {"d": 1}, ["d"]),
        ]), [5])
        self.assertEqual(agg["empty_result_rate"], 0.25)

    def test_healthy_export_passes_clean(self):
        report = run(make_export())
        self.assertEqual(report["verdict"], "PASS", report["findings"])
        self.assertEqual(report["metrics"]["per_k"]["5"]["recall_macro"], 1.0)
        self.assertEqual(report["metrics"]["mrr"], 1.0)

    def test_metric_floor_failure(self):
        export = make_export()
        for q in export["queries"]:
            q["retrieved"] = [{"chunk_id": "d01"}, {"chunk_id": "d02"}]
            q["answer"] = {"claims": [{"claim_id": "x", "citations": ["d01"]}]}
        report = run(export)
        self.assertEqual(report["verdict"], "FAIL")
        subjects = {f["subject_id"] for f in find(report, "metric-floor")}
        self.assertIn("recall@5", subjects)
        self.assertIn("mrr", subjects)

    def test_small_eval_set_warns(self):
        report = run(make_export(6))
        self.assertIn("small-eval-set", rules(report))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_no_relevant_rate_warns(self):
        export = make_export()
        for q in export["queries"][:6]:
            q["relevant"] = []
        report = run(export)
        self.assertIn("no-relevant-query", rules(report))
        self.assertEqual(report["metrics"]["eligible_queries"], 6)

    def test_empty_results_fail(self):
        export = make_export()
        for q in export["queries"][:3]:
            q["retrieved"] = []
            q["answer"] = {"claims": [{"claim_id": "x", "citations": []}]}
        report = run(export)
        self.assertIn("empty-result-rate", rules(report))

    def test_score_ties_counted_not_punished(self):
        export = make_export()
        for q in export["queries"]:
            for r in q["retrieved"]:
                r["score"] = 0.5
        report = run(export)
        self.assertEqual(report["metrics"]["score_tie_pairs"], 12 * 4)
        self.assertNotIn("score-order", rules(report))

    def test_score_order_warns(self):
        export = make_export()
        export["queries"][0]["retrieved"][0]["score"] = 0.1
        report = run(export)
        self.assertIn("score-order", rules(report))

    def test_rank_mismatch_warns(self):
        export = make_export()
        export["queries"][0]["retrieved"][1]["rank"] = 7
        self.assertIn("rank-mismatch", rules(run(export)))

    def test_duplicate_retrieved_warns(self):
        export = make_export()
        export["queries"][0]["retrieved"].append({"chunk_id": "d01"})
        self.assertIn("duplicate-retrieved", rules(run(export)))

    def test_bare_string_retrieved_accepted(self):
        export = make_export()
        export["queries"][0]["retrieved"] = ["c01a", "c01b", "d01"]
        report = run(export)
        self.assertNotIn("schema-validation", rules(report))


# ---------------------------------------------------------------------------
class TestSchemaAndHostileInput(unittest.TestCase):
    def test_unknown_top_field(self):
        export = make_export(secret_field_xyz=1)
        report = run(export)
        self.assertIn("schema-validation", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_unknown_query_field(self):
        export = make_export()
        export["queries"][0]["surprise"] = True
        self.assertIn("schema-validation", rules(run(export)))

    def test_unknown_chunk_field(self):
        export = make_export()
        export["corpus"]["chunks"][0]["surprise"] = 1
        self.assertIn("schema-validation", rules(run(export)))

    def test_present_but_null_queries(self):
        export = make_export(queries=None)
        report = run(export)
        self.assertIn("schema-validation", rules(report))
        self.assertIn("empty-export", rules(report))

    def test_boolean_is_not_a_grade(self):
        export = make_export()
        export["queries"][0]["relevant"][0]["grade"] = True
        self.assertIn("schema-validation", rules(run(export)))

    def test_boolean_is_not_latency(self):
        export = make_export()
        export["queries"][0]["latency_ms"] = True
        self.assertIn("schema-validation", rules(run(export)))

    def test_grade_out_of_range(self):
        export = make_export()
        export["queries"][0]["relevant"][0]["grade"] = 99
        self.assertIn("schema-validation", rules(run(export)))

    def test_negative_latency(self):
        export = make_export()
        export["queries"][0]["latency_ms"] = -5
        self.assertIn("schema-validation", rules(run(export)))

    def test_missing_segment_dimension(self):
        export = make_export()
        del export["queries"][0]["language"]
        self.assertIn("schema-validation", rules(run(export)))

    def test_duplicate_query_id(self):
        export = make_export()
        export["queries"].append(copy.deepcopy(export["queries"][0]))
        report = run(export)
        self.assertIn("duplicate-id", rules(report))
        self.assertEqual(report["summary"]["queries"], 12)

    def test_duplicate_chunk_id(self):
        export = make_export()
        export["corpus"]["chunks"].append(
            copy.deepcopy(export["corpus"]["chunks"][0]))
        self.assertIn("duplicate-id", rules(run(export)))

    def test_duplicate_qrel_chunk(self):
        export = make_export()
        export["queries"][0]["relevant"].append(
            {"chunk_id": "c01a", "grade": 1})
        self.assertIn("duplicate-id", rules(run(export)))

    def test_dangling_retrieved_reference(self):
        export = make_export()
        export["queries"][0]["retrieved"][2] = {"chunk_id": "ghost"}
        self.assertIn("dangling-reference", rules(run(export)))

    def test_dangling_qrel_reference(self):
        export = make_export()
        export["queries"][0]["relevant"].append(
            {"chunk_id": "ghost", "grade": 1})
        self.assertIn("dangling-reference", rules(run(export)))

    def test_empty_export_never_passes(self):
        export = make_export(queries=[])
        export["corpus"]["chunks"] = []
        report = run(export)
        self.assertIn("empty-export", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_naive_generated_at_is_input_error(self):
        export = make_export(generated_at="2026-12-20T10:00:00")
        with self.assertRaises(rag.InputError):
            run(export)

    def test_missing_generated_at_is_input_error(self):
        export = make_export()
        del export["generated_at"]
        with self.assertRaises(rag.InputError):
            run(export)

    def test_stale_export_fails(self):
        export = make_export(generated_at="2026-12-01T10:00:00Z")
        self.assertIn("stale-export", rules(run(export)))

    def test_future_export_fails_integrity(self):
        export = make_export(generated_at="2026-12-21T10:00:00Z")
        report = run(export)
        self.assertIn("future-export", rules(report))
        self.assertTrue(find(report, "future-export")[0]["integrity"])

    def test_huge_query_count_is_input_error(self):
        export = make_export()
        export["queries"] = [make_query(1)] * (rag.MAX_QUERIES + 1)
        with self.assertRaises(rag.InputError):
            run(export)

    def test_load_json_rejects_nan(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.json"
            p.write_text('{"a": NaN}')
            with self.assertRaises(rag.InputError):
                rag.load_json_file(p, "export")

    def test_load_json_rejects_infinity_literal(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.json"
            p.write_text('{"a": 1e999}')
            with self.assertRaises(rag.InputError):
                rag.load_json_file(p, "export")

    def test_load_json_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.json"
            p.write_text('{"a": 1, "a": 2}')
            with self.assertRaises(rag.InputError):
                rag.load_json_file(p, "export")

    def test_load_json_rejects_deep_nesting(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.json"
            p.write_text("[" * 150 + "]" * 150)
            with self.assertRaises(rag.InputError):
                rag.load_json_file(p, "export")

    def test_load_json_rejects_lone_surrogate(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.json"
            p.write_text('{"a": "\\ud800"}')
            with self.assertRaises(rag.InputError):
                rag.load_json_file(p, "export")

    def test_load_json_rejects_invalid_utf8(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.json"
            p.write_bytes(b'{"a": "\xff"}')
            with self.assertRaises(rag.InputError):
                rag.load_json_file(p, "export")

    def test_load_json_missing_file(self):
        with self.assertRaises(rag.InputError):
            rag.load_json_file("/nonexistent/nope.json", "export")

    def test_non_object_top_level(self):
        with self.assertRaises(rag.InputError):
            run([1, 2, 3])


# ---------------------------------------------------------------------------
class TestCorpusIndexEmbedding(unittest.TestCase):
    def test_corpus_version_mismatch(self):
        export = make_export()
        export["index"]["corpus_version"] = "v6"
        self.assertIn("corpus-version-mismatch", rules(run(export)))

    def test_stale_index_predates_corpus(self):
        export = make_export()
        export["index"]["built_at"] = "2026-12-01T08:00:00Z"
        self.assertIn("stale-index", rules(run(export)))

    def test_index_age_limit(self):
        export = make_export()
        export["policy"]["max_index_age_hours"] = 12
        self.assertIn("stale-index", rules(run(export)))

    def test_chunk_count_mismatch(self):
        export = make_export()
        export["index"]["chunk_count"] = 999
        self.assertIn("chunk-count-mismatch", rules(run(export)))

    def test_embedding_model_mismatch(self):
        export = make_export(query_embedding={"model": "other",
                                              "version": "2.1"})
        report = run(export)
        self.assertIn("embedding-mismatch", rules(report))
        self.assertTrue(find(report, "embedding-mismatch")[0]["integrity"])

    def test_embedding_version_mismatch(self):
        export = make_export(query_embedding={"model": "embed-x",
                                              "version": "3.0"})
        self.assertIn("embedding-mismatch", rules(run(export)))

    def test_per_query_embedding_override_mismatch(self):
        export = make_export()
        export["queries"][0]["embedding_version"] = "9.9"
        report = run(export)
        subjects = {f["subject_id"] for f in find(report, "embedding-mismatch")}
        self.assertIn("q01", subjects)

    def test_duplicate_content_warns_below_rate(self):
        export = make_export()
        export["corpus"]["chunks"][1]["content_hash"] = \
            export["corpus"]["chunks"][0]["content_hash"]
        report = run(export)
        dup = find(report, "duplicate-content")
        self.assertTrue(dup)
        # 1 extra of 27 chunks = 3.7% > 2% limit, so it must fail:
        self.assertEqual(dup[0]["severity"], "fail")

    def test_duplicate_content_small_rate_warns(self):
        export = make_export(60)
        export["corpus"]["chunks"][1]["content_hash"] = \
            export["corpus"]["chunks"][0]["content_hash"]
        dup = find(run(export), "duplicate-content")
        self.assertEqual(dup[0]["severity"], "warn")  # 1/123 < 2%

    def test_near_duplicate_content(self):
        export = make_export()
        export["corpus"]["chunks"][1]["normalized_hash"] = \
            export["corpus"]["chunks"][0]["normalized_hash"]
        self.assertIn("near-duplicate-content", rules(run(export)))

    def test_exact_duplicate_not_also_near(self):
        export = make_export()
        export["corpus"]["chunks"][1]["content_hash"] = \
            export["corpus"]["chunks"][0]["content_hash"]
        export["corpus"]["chunks"][1]["normalized_hash"] = \
            export["corpus"]["chunks"][0]["normalized_hash"]
        report = run(export)
        self.assertIn("duplicate-content", rules(report))
        self.assertNotIn("near-duplicate-content", rules(report))


class TestLeakageAndCitations(unittest.TestCase):
    def test_leakage_origin_eval_query(self):
        export = make_export()
        export["corpus"]["chunks"][0]["metadata"] = {"origin": "eval_query"}
        report = run(export)
        self.assertIn("eval-leakage", rules(report))
        self.assertTrue(find(report, "eval-leakage")[0]["integrity"])

    def test_leakage_contains_query_ids(self):
        export = make_export()
        export["corpus"]["chunks"][0]["metadata"] = {
            "contains_query_ids": ["q01"]}
        self.assertIn("eval-leakage", rules(run(export)))

    def test_leakage_gold_for_query_ids(self):
        export = make_export()
        export["corpus"]["chunks"][0]["metadata"] = {
            "gold_for_query_ids": ["q02"]}
        self.assertIn("eval-leakage", rules(run(export)))

    def test_leakage_metadata_for_unknown_query_still_leakage(self):
        # Gold-label metadata in the index fails regardless of whether
        # the named ids are in this eval set (naming other ids must not
        # be an evasion).
        export = make_export()
        export["corpus"]["chunks"][0]["metadata"] = {
            "gold_for_query_ids": ["some-other-eval-q"]}
        self.assertIn("eval-leakage", rules(run(export)))

    def test_leakage_query_text_hash_in_chunk(self):
        export = make_export()
        export["queries"][0]["text_hash"] = "hash-c01a"
        self.assertIn("eval-leakage", rules(run(export)))

    def test_leakage_query_text_inside_chunk_text(self):
        export = make_export()
        export["queries"][0]["text"] = "How do I reset my password please?"
        export["corpus"]["chunks"][2]["text"] = \
            "FAQ: how do i reset my password please? Click settings."
        self.assertIn("eval-leakage", rules(run(export)))

    def test_short_query_text_not_substring_leakage(self):
        export = make_export()
        export["queries"][0]["text"] = "reset password"
        export["corpus"]["chunks"][2]["text"] = "reset password here"
        self.assertNotIn("eval-leakage", rules(run(export)))

    def test_fabricated_citation_not_retrieved(self):
        export = make_export()
        # c02a exists in corpus but was not retrieved for q01
        export["queries"][0]["answer"]["claims"][0]["citations"] = ["c02a"]
        report = run(export)
        self.assertIn("fabricated-citation", rules(report))
        self.assertTrue(find(report, "fabricated-citation")[0]["integrity"])

    def test_fabricated_citation_unknown_chunk(self):
        export = make_export()
        export["queries"][0]["answer"]["claims"][0]["citations"] = ["ghost"]
        report = run(export)
        fab = find(report, "fabricated-citation")[0]
        self.assertEqual(fab["evidence"]["unknown_chunk_ids"], ["ghost"])

    def test_citation_coverage_floor(self):
        export = make_export()
        for q in export["queries"]:
            q["answer"]["claims"][0]["citations"] = []
        report = run(export)
        self.assertIn("citation-coverage", rules(report))
        self.assertEqual(report["citations"]["coverage"], 0.0)

    def test_citation_coverage_partial(self):
        export = make_export()
        for q in export["queries"]:
            q["answer"]["claims"].append(
                {"claim_id": "extra", "citations": []})
        report = run(export)
        self.assertEqual(report["citations"]["coverage"], 0.5)
        self.assertIn("citation-coverage", rules(report))

    def test_missing_citation_evidence_warns(self):
        export = make_export()
        for q in export["queries"]:
            q["answer"] = None
        report = run(export)
        self.assertIn("missing-citation-evidence", rules(report))
        self.assertEqual(
            report["summary"]["skipped_checks"].get(
                "citation_grounding_no_claims"), 1)

    def test_nonrelevant_citation_warns(self):
        export = make_export()
        for q in export["queries"]:
            q["answer"]["claims"][0]["citations"] = ["d01"]
        report = run(export)
        self.assertIn("nonrelevant-citation", rules(report))
        self.assertEqual(
            report["citations"]["nonrelevant_citation_rate"], 1.0)

    def test_claim_without_citations_field_is_schema_error(self):
        export = make_export()
        del export["queries"][0]["answer"]["claims"][0]["citations"]
        self.assertIn("schema-validation", rules(run(export)))


class TestSegmentsBudgetsDeclared(unittest.TestCase):
    def test_broken_slice_hidden_by_average(self):
        export = make_export()
        for q in export["queries"][:6]:
            q["language"] = "he"
            q["retrieved"] = [{"chunk_id": "d01"}, {"chunk_id": "d02"}]
            q["answer"] = {"claims": [{"claim_id": "x",
                                       "citations": ["d01"]}]}
        report = run(export)
        subjects = {f["subject_id"] for f in find(report, "segment-floor")}
        self.assertIn("language=he:recall", subjects)
        self.assertIn("language=he:ndcg", subjects)
        self.assertEqual(
            report["segments"]["language"]["he"]["recall_at_primary"], 0.0)
        self.assertEqual(
            report["segments"]["language"]["en"]["recall_at_primary"], 1.0)

    def test_small_segment_warns_not_floors(self):
        export = make_export()
        export["queries"][0]["language"] = "fr"
        export["queries"][0]["retrieved"] = [{"chunk_id": "d01"}]
        report = run(export)
        self.assertIn("small-segment", rules(report))
        subjects = {f["subject_id"] for f in find(report, "segment-floor")}
        self.assertNotIn("language=fr:recall", subjects)

    def test_latency_p95_budget(self):
        export = make_export()
        for q in export["queries"]:
            q["latency_ms"] = 9000
        report = run(export)
        subjects = {f["subject_id"] for f in find(report, "latency-budget")}
        self.assertEqual(subjects, {"latency_p50_ms", "latency_p95_ms"})
        self.assertEqual(report["latency"]["p50_ms"], 9000)

    def test_latency_percentiles_reported(self):
        export = make_export()
        for i, q in enumerate(export["queries"]):
            q["latency_ms"] = 100 * (i + 1)  # 100..1200
        report = run(export)
        self.assertEqual(report["latency"]["p50_ms"], 600)
        self.assertEqual(report["latency"]["p95_ms"], 1200)

    def test_cost_budget(self):
        export = make_export()
        for q in export["queries"]:
            q["cost_usd"] = 0.5
        self.assertIn("cost-budget", rules(run(export)))

    def test_total_cost_budget(self):
        export = make_export()
        export["policy"]["max_total_cost_usd"] = 0.05
        report = run(export)
        subjects = {f["subject_id"] for f in find(report, "cost-budget")}
        self.assertIn("total_cost_usd", subjects)

    def test_missing_cost_evidence_warns(self):
        export = make_export()
        for q in export["queries"]:
            q["cost_usd"] = None
        self.assertIn("missing-cost-evidence", rules(run(export)))

    def test_declared_metrics_match(self):
        export = make_export(declared_metrics={
            "recall_at_k": {"5": 1.0}, "precision_at_k": {"5": 0.4},
            "mrr": 1.0, "map": 1.0, "empty_result_rate": 0.0,
            "citation_coverage": 1.0})
        report = run(export)
        self.assertNotIn("declared-metric-mismatch", rules(report))
        self.assertEqual(report["verdict"], "PASS")

    def test_declared_metric_mismatch_integrity(self):
        export = make_export(declared_metrics={"recall_at_k": {"5": 0.99},
                                               "mrr": 0.5})
        # recall@5 really is 1.0 (diff 0.01 > tol), mrr really 1.0
        report = run(export)
        subjects = {f["subject_id"]
                    for f in find(report, "declared-metric-mismatch")}
        self.assertEqual(subjects, {"recall@5", "mrr"})
        self.assertTrue(
            find(report, "declared-metric-mismatch")[0]["integrity"])

    def test_declared_within_tolerance(self):
        export = make_export(declared_metrics={"mrr": 0.9995})
        self.assertNotIn("declared-metric-mismatch", rules(run(export)))

    def test_declared_unknown_k_recomputed(self):
        export = make_export(declared_metrics={"recall_at_k": {"2": 1.0}})
        self.assertNotIn("declared-metric-mismatch", rules(run(export)))
        export2 = make_export(declared_metrics={"recall_at_k": {"2": 0.5}})
        self.assertIn("declared-metric-mismatch", rules(run(export2)))

    def test_declared_unknown_metric_name(self):
        export = make_export(declared_metrics={"f1_at_k": {"5": 0.5}})
        self.assertIn("schema-validation", rules(run(export)))

    def test_declared_absent_is_skipped_not_failed(self):
        report = run(make_export())
        self.assertEqual(report["summary"]["skipped_checks"].get(
            "declared_metrics_absent"), 1)


# ---------------------------------------------------------------------------
class TestRegression(unittest.TestCase):
    def with_baseline(self, export, transform):
        results = []
        for q in export["queries"]:
            ids = [r["chunk_id"] for r in q["retrieved"]]
            results.append({"query_id": q["query_id"],
                            "retrieved": transform(q, ids)})
        export["baseline"] = {"label": "prev", "results": results}
        return export

    def test_no_regression_when_identical(self):
        export = self.with_baseline(make_export(), lambda q, ids: ids)
        report = run(export)
        self.assertNotIn("regression-drop", rules(report))
        reg = report["regression"]["per_metric"]["recall"]
        self.assertEqual(reg["mean_delta"], 0.0)
        self.assertEqual(reg["ties"], 12)

    def test_regression_drop_fails(self):
        # candidate loses: baseline had relevant first, candidate now broken
        export = make_export()
        self.with_baseline(export, lambda q, ids: ids)
        for q in export["queries"]:
            q["retrieved"] = [{"chunk_id": "d01"}, {"chunk_id": "d02"}]
            q["answer"] = {"claims": [{"claim_id": "x",
                                       "citations": ["d01"]}]}
        report = run(export)
        self.assertIn("regression-drop", rules(report))

    def test_improvement_no_drop(self):
        export = self.with_baseline(
            make_export(), lambda q, ids: ["d01", "d02"] + ids[:3])
        report = run(export)
        self.assertNotIn("regression-drop", rules(report))
        self.assertGreater(
            report["regression"]["per_metric"]["ndcg"]["mean_delta"], 0)

    def test_small_sample_no_significance_claim(self):
        export = self.with_baseline(
            make_export(), lambda q, ids: ["d01"] + ids)
        report = run(export)
        self.assertIn("regression-small-sample", rules(report))
        for entry in report["regression"]["per_metric"].values():
            self.assertFalse(entry["significance_claimed"])

    def test_significance_claimed_with_enough_pairs(self):
        export = make_export(30)
        export["policy"]["min_paired_queries_for_significance"] = 20
        self.with_baseline(export, lambda q, ids: ["d01", "d02"] + ids[:3])
        report = run(export)
        ndcg = report["regression"]["per_metric"]["ndcg"]
        self.assertEqual(ndcg["wins"], 30)
        self.assertTrue(ndcg["significance_claimed"])
        self.assertLess(ndcg["sign_test_p"], 0.05)

    def test_unpaired_queries_warn(self):
        export = self.with_baseline(make_export(), lambda q, ids: ids)
        export["baseline"]["results"] = export["baseline"]["results"][:-2]
        export["baseline"]["results"].append(
            {"query_id": "qXX", "retrieved": ["d01"]})
        report = run(export)
        self.assertIn("unpaired-baseline-query", rules(report))
        self.assertEqual(report["regression"]["paired_queries"], 10)

    def test_baseline_qrels_mismatch_integrity(self):
        export = self.with_baseline(make_export(), lambda q, ids: ids)
        export["baseline"]["results"][0]["relevant"] = [
            {"chunk_id": "d01", "grade": 3}]
        report = run(export)
        self.assertIn("baseline-qrels-mismatch", rules(report))

    def test_baseline_export_file_comparison(self):
        candidate = make_export()
        baseline = make_export()
        for q in baseline["queries"]:
            q["retrieved"] = [{"chunk_id": "d01"}] + q["retrieved"]
        report = run(candidate, baseline_export_raw=baseline)
        self.assertNotIn("regression-drop", rules(report))
        self.assertEqual(report["regression"]["paired_queries"], 12)

    def test_ambiguous_baseline_fails(self):
        export = self.with_baseline(make_export(), lambda q, ids: ids)
        report = run(export, baseline_export_raw=make_export())
        self.assertIn("ambiguous-baseline", rules(report))

    def test_per_query_deltas_reported(self):
        export = self.with_baseline(
            make_export(), lambda q, ids: ["d01"] + ids)
        report = run(export)
        deltas = report["regression"]["per_query_deltas"]
        self.assertEqual(len(deltas), 12)
        self.assertIn("ndcg_delta", deltas[0])

    def test_drop_within_tolerance_passes(self):
        export = make_export(30)
        self.with_baseline(export, lambda q, ids: ids)
        # break exactly one query: mean recall delta = -1/30 = -0.033 > 0.02
        # tolerance, so use a looser pinned tolerance instead
        export["policy"]["max_recall_drop"] = 0.05
        export["policy"]["max_ndcg_drop"] = 0.05
        export["policy"]["max_mrr_drop"] = 0.05
        q = export["queries"][0]
        q["retrieved"] = [{"chunk_id": "d01"}]
        q["answer"] = {"claims": [{"claim_id": "x", "citations": ["d01"]}]}
        report = run(export)
        self.assertNotIn("regression-drop", rules(report))


# ---------------------------------------------------------------------------
class TestPolicyHardFloors(unittest.TestCase):
    def weakened(self, field, value):
        export = make_export()
        export["policy"][field] = value
        return run(export)

    def assert_clamped(self, field, value):
        report = self.weakened(field, value)
        subjects = {f["subject_id"]
                    for f in find(report, "policy-hard-floor")}
        self.assertIn(field, subjects, report["findings"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_waiver_days_cap(self):
        self.assert_clamped("waiver_max_days", 365)

    def test_declared_tolerance_cap(self):
        self.assert_clamped("declared_metric_tolerance", 0.5)

    def test_export_age_cap(self):
        self.assert_clamped("max_export_age_hours", 10000)

    def test_future_tolerance_cap(self):
        self.assert_clamped("future_tolerance_minutes", 10000)

    def test_paired_significance_floor(self):
        self.assert_clamped("min_paired_queries_for_significance", 2)

    def test_small_sample_floor(self):
        self.assert_clamped("small_sample_warn_below", 1)

    def test_segment_min_queries_cap(self):
        self.assert_clamped("segment_min_queries", 500)

    def test_regression_drop_cap(self):
        self.assert_clamped("max_recall_drop", 0.9)

    def test_citation_coverage_floor(self):
        self.assert_clamped("min_citation_coverage", 0.0)

    def test_segment_recall_floor(self):
        self.assert_clamped("segment_min_recall", 0.0)

    def test_recall_floor_hard_minimum(self):
        self.assert_clamped("min_recall_at_primary", 0.0)

    def test_alpha_cap(self):
        self.assert_clamped("significance_alpha", 0.5)

    def test_empty_rate_cap(self):
        self.assert_clamped("max_empty_result_rate", 1.0)

    def test_clamped_value_actually_applied(self):
        # Tolerance attempted 0.5, clamped to 0.01: a 0.05 declared error
        # must still mismatch.
        export = make_export(declared_metrics={"mrr": 0.95})
        export["policy"]["declared_metric_tolerance"] = 0.5
        report = run(export)
        self.assertIn("declared-metric-mismatch", rules(report))
        self.assertIn("policy-hard-floor", rules(report))

    def test_unknown_policy_field_embedded(self):
        export = make_export()
        export["policy"]["disable_leakage_check"] = True
        report = run(export)
        self.assertIn("policy-validation", rules(report))

    def test_policy_wrong_type_embedded(self):
        export = make_export()
        export["policy"]["min_mrr"] = "high"
        self.assertIn("policy-validation", rules(run(export)))

    def test_policy_bool_is_not_number(self):
        export = make_export()
        export["policy"]["min_mrr"] = True
        self.assertIn("policy-validation", rules(run(export)))

    def test_policy_file_invalid_is_input_error(self):
        with self.assertRaises(rag.InputError):
            run(make_export(), policy_file_raw={"min_mrr": "high"})

    def test_policy_file_unknown_field_is_input_error(self):
        with self.assertRaises(rag.InputError):
            run(make_export(), policy_file_raw={"nope": 1})

    def test_policy_source_reported(self):
        self.assertEqual(run(make_export())["policy_source"], "embedded")
        report = run(make_export(), policy_file_raw={"waivers": []})
        self.assertEqual(report["policy_source"], "file+embedded")
        export = make_export()
        del export["policy"]
        self.assertEqual(run(export)["policy_source"], "default")

    def test_primary_k_added_to_k_values(self):
        export = make_export()
        export["policy"]["primary_k"] = 7
        export["policy"]["k_values"] = [5]
        report = run(export)
        self.assertEqual(report["k_values"], [5, 7])
        self.assertIn("7", report["metrics"]["per_k"])


class TestWaivers(unittest.TestCase):
    def slow_export(self, waivers):
        export = make_export()
        for q in export["queries"]:
            q["latency_ms"] = 9000
        export["policy"]["waivers"] = waivers
        return export

    def waiver(self, subject, **overrides):
        w = {"rule": "latency-budget", "subject_type": "metric",
             "subject_id": subject,
             "reason": "known infra migration, tracked in ticket",
             "requested_by": "alice", "approved_by": "bob",
             "expires_on": "2027-01-15"}
        w.update(overrides)
        return w

    def test_valid_waivers_pass_with_waivers_never_clean(self):
        export = self.slow_export([self.waiver("latency_p50_ms"),
                                   self.waiver("latency_p95_ms")])
        report = run(export)
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(report["summary"]["waived"], 2)

    def test_one_waiver_waives_one_finding(self):
        export = self.slow_export([self.waiver("latency_p50_ms")])
        report = run(export)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(report["summary"]["waived"], 1)

    def test_integrity_rule_cannot_be_waived(self):
        export = make_export()
        export["queries"][0]["answer"]["claims"][0]["citations"] = ["ghost"]
        export["policy"]["waivers"] = [{
            "rule": "fabricated-citation", "subject_type": "query",
            "subject_id": "q01", "reason": "please ignore this one time",
            "requested_by": "alice", "approved_by": "bob",
            "expires_on": "2027-01-15"}]
        report = run(export)
        self.assertIn("waiver-invalid", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_leakage_cannot_be_waived(self):
        export = make_export()
        export["corpus"]["chunks"][0]["metadata"] = {"origin": "eval_query"}
        export["policy"]["waivers"] = [{
            "rule": "eval-leakage", "subject_type": "corpus",
            "subject_id": "c01a", "reason": "please ignore this one time",
            "requested_by": "alice", "approved_by": "bob",
            "expires_on": "2027-01-15"}]
        self.assertIn("waiver-invalid", rules(run(export)))

    def test_expired_waiver_invalid(self):
        export = self.slow_export([self.waiver("latency_p50_ms",
                                               expires_on="2026-12-01")])
        self.assertIn("waiver-invalid", rules(run(export)))

    def test_waiver_expiry_beyond_cap_invalid(self):
        export = self.slow_export([self.waiver("latency_p50_ms",
                                               expires_on="2028-01-15")])
        self.assertIn("waiver-invalid", rules(run(export)))

    def test_waiver_expiry_format_strict(self):
        export = self.slow_export([self.waiver("latency_p50_ms",
                                               expires_on="20270115")])
        self.assertIn("waiver-invalid", rules(run(export)))

    def test_self_approval_invalid(self):
        export = self.slow_export([self.waiver("latency_p50_ms",
                                               approved_by="alice")])
        self.assertIn("waiver-invalid", rules(run(export)))

    def test_self_approval_folded_variants(self):
        export = self.slow_export([self.waiver("latency_p50_ms",
                                               requested_by="álice",
                                               approved_by="Alice")])
        self.assertIn("waiver-invalid", rules(run(export)))

    def test_short_reason_invalid(self):
        export = self.slow_export([self.waiver("latency_p50_ms",
                                               reason="ok")])
        self.assertIn("waiver-invalid", rules(run(export)))

    def test_unknown_rule_waiver_invalid(self):
        export = self.slow_export([self.waiver("latency_p50_ms",
                                               rule="no-such-rule")])
        self.assertIn("waiver-invalid", rules(run(export)))

    def test_unused_waiver_warns(self):
        export = make_export()
        export["policy"]["waivers"] = [self.waiver("latency_p50_ms")]
        report = run(export)
        self.assertIn("waiver-unused", rules(report))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_subject_match_is_exact_case(self):
        export = self.slow_export([self.waiver("LATENCY_P50_MS")])
        report = run(export)
        self.assertIn("waiver-unused", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_segment_floor_waiver_subject(self):
        export = make_export()
        for q in export["queries"][:6]:
            q["language"] = "he"
            q["retrieved"] = [{"chunk_id": "d01"}]
            q["answer"] = {"claims": [{"claim_id": "x",
                                       "citations": ["d01"]}]}
        export["policy"]["waivers"] = [{
            "rule": "segment-floor", "subject_type": "segment",
            "subject_id": "language=he:recall",
            "reason": "hebrew corpus rebuild already scheduled",
            "requested_by": "alice", "approved_by": "bob",
            "expires_on": "2027-01-15"}]
        report = run(export)
        waived = [f for f in report["findings"] if f["waived"]]
        self.assertEqual(len(waived), 1)
        self.assertEqual(waived[0]["subject_id"], "language=he:recall")


# ---------------------------------------------------------------------------
class TestMaskingAndFingerprint(unittest.TestCase):
    def secret_export(self):
        export = make_export()
        export["queries"][0]["query_id"] = "secret-query-xyz"
        export["queries"][0]["answer"]["claims"][0]["citations"] = \
            ["secret-ghost-chunk"]
        export["secret_field_xyz"] = 1
        return export

    def test_masked_hides_ids(self):
        report = rag.mask_report(run(self.secret_export()))
        blob = json.dumps(report)
        for token in ("secret-query-xyz", "secret-ghost-chunk",
                      "secret_field_xyz", "idx-main", "embed-x", "prod"):
            self.assertNotIn(token, blob)
        self.assertEqual(report["fingerprint"], "masked")

    def test_masked_pseudonyms_consistent(self):
        report = rag.mask_report(run(self.secret_export()))
        fab = find(report, "fabricated-citation")[0]
        self.assertTrue(fab["subject_id"].startswith("query-"))
        self.assertIn(fab["subject_id"], fab["message"])

    def test_masked_segments_stay_distinct(self):
        export = make_export()
        for q in export["queries"][:6]:
            q["language"] = "he"
        report = rag.mask_report(run(export))
        self.assertEqual(len(report["segments"]["language"]), 2)

    def test_masked_waiver_people_hidden(self):
        export = make_export()
        for q in export["queries"]:
            q["latency_ms"] = 9000
        export["policy"]["waivers"] = [{
            "rule": "latency-budget", "subject_type": "metric",
            "subject_id": "latency_p50_ms",
            "reason": "secret reason text here",
            "requested_by": "alice-secret", "approved_by": "bob-secret",
            "expires_on": "2027-01-15"}]
        report = rag.mask_report(run(export))
        blob = json.dumps(report)
        for token in ("alice-secret", "bob-secret", "secret reason"):
            self.assertNotIn(token, blob)

    def test_unmasked_keeps_ids(self):
        report = run(self.secret_export())
        report.pop("_identifiers", None)
        self.assertIn("secret-query-xyz", json.dumps(report))

    def test_fingerprint_stable_under_reordering(self):
        a = make_export()
        b = copy.deepcopy(a)
        b["queries"] = list(reversed(b["queries"]))
        b["corpus"]["chunks"] = list(reversed(b["corpus"]["chunks"]))
        for q in b["queries"]:
            q["relevant"] = list(reversed(q["relevant"]))
        self.assertEqual(run(a)["fingerprint"], run(b)["fingerprint"])

    def test_fingerprint_ignores_generated_at(self):
        a = make_export()
        b = make_export(generated_at="2026-12-20T11:00:00Z")
        self.assertEqual(run(a)["fingerprint"], run(b)["fingerprint"])

    def test_fingerprint_changes_with_retrieved_order(self):
        a = make_export()
        b = copy.deepcopy(a)
        b["queries"][0]["retrieved"] = list(
            reversed(b["queries"][0]["retrieved"]))
        self.assertNotEqual(run(a)["fingerprint"], run(b)["fingerprint"])

    def test_fingerprint_changes_with_weakening_attempt(self):
        a = make_export()
        b = copy.deepcopy(a)
        b["policy"]["declared_metric_tolerance"] = 0.5
        c = copy.deepcopy(a)
        c["policy"]["declared_metric_tolerance"] = 0.9
        # both clamp to 0.01, but attempted policy differs -> fingerprint too
        self.assertNotEqual(run(b)["fingerprint"], run(c)["fingerprint"])

    def test_fingerprint_restating_default_is_same(self):
        a = make_export()
        b = copy.deepcopy(a)
        b["policy"]["min_mrr"] = rag.DEFAULT_POLICY["min_mrr"]
        self.assertEqual(run(a)["fingerprint"], run(b)["fingerprint"])

    def test_fingerprint_is_sha256_hex(self):
        fp = run(make_export())["fingerprint"]
        self.assertEqual(len(fp), 64)
        int(fp, 16)


# ---------------------------------------------------------------------------
class TestCLI(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "rag_guard.py"), *args],
            capture_output=True, text=True, cwd=ROOT)

    def test_healthy_example_passes_with_template_policy(self):
        proc = self.cli("check", "examples/healthy.json",
                        "--policy", "templates/policy-template.json",
                        "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("PASS", proc.stdout)

    def test_breaking_example_fails(self):
        proc = self.cli("check", "examples/breaking.json",
                        "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAIL", proc.stdout)
        self.assertIn("eval-leakage", proc.stdout)
        self.assertIn("fabricated-citation", proc.stdout)

    def test_json_format_parses(self):
        proc = self.cli("check", "examples/healthy.json",
                        "--policy", "templates/policy-template.json",
                        "--now", "2026-12-20T12:00:00Z", "--format", "json")
        report = json.loads(proc.stdout)
        self.assertEqual(report["verdict"], "PASS")
        self.assertNotIn("_identifiers", report)

    def test_md_format(self):
        proc = self.cli("check", "examples/breaking.json",
                        "--now", "2026-12-20T12:00:00Z", "--format", "md")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("| severity | rule |", proc.stdout)

    def test_masked_cli(self):
        proc = self.cli("check", "examples/breaking.json",
                        "--now", "2026-12-20T12:00:00Z", "--masked",
                        "--format", "json")
        report = json.loads(proc.stdout)
        self.assertEqual(report["fingerprint"], "masked")
        self.assertNotIn("c9-ghost", proc.stdout)

    def test_invalid_json_exit_2_no_traceback(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.json"
            p.write_text("{not json")
            proc = self.cli("check", str(p))
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_missing_file_exit_2(self):
        proc = self.cli("check", "/nonexistent/nope.json")
        self.assertEqual(proc.returncode, 2)

    def test_naive_now_exit_2(self):
        proc = self.cli("check", "examples/healthy.json",
                        "--now", "2026-12-20T12:00:00")
        self.assertEqual(proc.returncode, 2)

    def test_explain_rule(self):
        proc = self.cli("explain", "eval-leakage")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("unwaivable", proc.stdout)

    def test_explain_unknown_rule(self):
        proc = self.cli("explain", "no-such-rule")
        self.assertEqual(proc.returncode, 2)

    def test_fingerprint_command(self):
        proc = self.cli("fingerprint", "examples/healthy.json")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(proc.stdout.strip()), 64)
        proc = self.cli("fingerprint", "examples/healthy.json", "--masked")
        self.assertEqual(proc.stdout.strip(), "masked")

    def test_baseline_flag(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "base.json"
            base.write_text(json.dumps(make_export()))
            cand = Path(td) / "cand.json"
            cand.write_text(json.dumps(make_export()))
            proc = self.cli("check", str(cand), "--baseline", str(base),
                            "--now", "2026-12-20T12:00:00Z",
                            "--format", "json")
        report = json.loads(proc.stdout)
        self.assertEqual(report["regression"]["paired_queries"], 12)

    def test_remediation_plan_ordered_fail_first(self):
        report = run(make_export(6))  # small-eval-set warn only
        export = make_export()
        for q in export["queries"]:
            q["latency_ms"] = 9000
        report = run(export)
        severities = [s["severity"] for s in report["remediation"]]
        self.assertEqual(severities, sorted(
            severities, key=lambda s: 0 if s == "fail" else 1))


# ---------------------------------------------------------------------------
class TestPartialEvidence(unittest.TestCase):
    """B1: partial citation/cost/latency evidence never earns clean PASS."""

    def test_one_of_twelve_claims_and_cost_fails(self):
        export = make_export()
        for q in export["queries"][1:]:
            q["answer"] = None
            q["cost_usd"] = None
        report = run(export)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("partial-citation-evidence", rules(report))
        self.assertIn("partial-cost-evidence", rules(report))
        self.assertEqual(report["citations"]["queries_with_claims"], 1)
        self.assertEqual(report["citations"]["queries"], 12)
        self.assertAlmostEqual(
            report["citations"]["claim_evidence_rate"], 1 / 12, places=5)
        self.assertAlmostEqual(
            report["cost"]["cost_evidence_rate"], 1 / 12, places=5)

    def test_empty_claims_list_counts_as_no_evidence(self):
        export = make_export()
        for q in export["queries"][1:]:
            q["answer"] = {"claims": []}
        self.assertIn("partial-citation-evidence", rules(run(export)))

    def test_evidence_at_floor_passes(self):
        export = make_export(10)
        export["policy"]["small_sample_warn_below"] = 10
        export["queries"][0]["answer"] = None
        export["queries"][0]["cost_usd"] = None
        report = run(export)  # 9/10 = 0.9 meets the default floor
        self.assertNotIn("partial-citation-evidence", rules(report))
        self.assertNotIn("partial-cost-evidence", rules(report))

    def test_evidence_floor_cannot_be_weakened_below_hard_floor(self):
        export = make_export()
        export["policy"]["min_claim_evidence_rate"] = 0.0
        export["policy"]["min_cost_evidence_rate"] = 0.1
        report = run(export)
        subjects = {f["subject_id"]
                    for f in find(report, "policy-hard-floor")}
        self.assertIn("min_claim_evidence_rate", subjects)
        self.assertIn("min_cost_evidence_rate", subjects)

    def test_partial_latency_evidence_fails(self):
        export = make_export()
        export["queries"][0]["latency_ms"] = None
        report = run(export)
        self.assertIn("partial-latency-evidence", rules(report))
        self.assertEqual(report["latency"]["queries_with_latency"], 11)
        self.assertEqual(report["latency"]["queries"], 12)

    def test_no_claims_at_all_is_missing_not_partial(self):
        export = make_export()
        for q in export["queries"]:
            q["answer"] = None
            q["cost_usd"] = None
        report = run(export)
        self.assertIn("missing-citation-evidence", rules(report))
        self.assertIn("missing-cost-evidence", rules(report))
        self.assertNotIn("partial-citation-evidence", rules(report))
        self.assertNotIn("partial-cost-evidence", rules(report))
        self.assertNotEqual(report["verdict"], "PASS")


class TestHostileIntegers(unittest.TestCase):
    """B2: hostile magnitudes are clean errors, never tracebacks."""

    def test_huge_latency_is_schema_failure_not_overflow(self):
        export = make_export()
        export["queries"][0]["latency_ms"] = 10 ** 400
        report = run(export)
        self.assertIn("schema-validation", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_huge_cost_score_rank_chunk_count(self):
        for mutate in (
                lambda e: e["queries"][0].update(cost_usd=10 ** 400),
                lambda e: e["queries"][0]["retrieved"][0].update(
                    score=10 ** 400),
                lambda e: e["queries"][0]["retrieved"][0].update(
                    rank=10 ** 400),
                lambda e: e["index"].update(chunk_count=10 ** 400),
                lambda e: e["queries"][0]["relevant"][0].update(
                    grade=10 ** 400)):
            export = make_export()
            mutate(export)
            self.assertIn("schema-validation", rules(run(export)))

    def test_huge_policy_value_rejected(self):
        export = make_export()
        export["policy"]["max_latency_p50_ms"] = 10 ** 400
        self.assertIn("policy-validation", rules(run(export)))
        with self.assertRaises(rag.InputError):
            run(make_export(),
                policy_file_raw={"max_latency_p50_ms": 10 ** 400})

    def test_huge_declared_k_string(self):
        export = make_export(
            declared_metrics={"recall_at_k": {"9" * 5001: 1.0}})
        self.assertIn("schema-validation", rules(run(export)))

    def test_load_json_5001_digit_int_is_input_error(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.json"
            p.write_text('{"a": ' + "9" * 5001 + "}")
            with self.assertRaises(rag.InputError):
                rag.load_json_file(p, "export")

    def test_cli_huge_int_exit_2_no_traceback(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.json"
            text = json.dumps(make_export()).replace(
                '"latency_ms": 300', '"latency_ms": ' + "9" * 5001, 1)
            p.write_text(text)
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "rag_guard.py"),
                 "check", str(p)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_fingerprint_survives_huge_int(self):
        export = make_export()
        export["queries"][0]["latency_ms"] = 10 ** 400
        self.assertEqual(len(run(export)["fingerprint"]), 64)


class TestMaskingLeaksAndSpeed(unittest.TestCase):
    """B3/B4: masked report leaks nothing exporter-supplied; linear time."""

    def test_masked_chunk_origin_redacted(self):
        export = make_export()
        export["corpus"]["chunks"][0]["metadata"] = {
            "origin": "secret-origin-zzz"}
        blob = json.dumps(rag.mask_report(run(export)))
        self.assertNotIn("secret-origin-zzz", blob)

    def test_masked_unknown_policy_field_redacted(self):
        export = make_export()
        export["policy"]["secret_policy_field_zzz"] = 1
        blob = json.dumps(rag.mask_report(run(export)))
        self.assertNotIn("secret_policy_field_zzz", blob)

    def test_masked_unknown_waiver_field_redacted(self):
        export = make_export()
        export["policy"]["waivers"] = [{
            "rule": "latency-budget", "subject_type": "metric",
            "subject_id": "latency_p50_ms",
            "reason": "known infra migration tracked",
            "requested_by": "alice", "approved_by": "bob",
            "expires_on": "2027-01-15", "secret_waiver_field_zzz": 1}]
        blob = json.dumps(rag.mask_report(run(export)))
        self.assertNotIn("secret_waiver_field_zzz", blob)

    def test_masked_baseline_export_query_ids_redacted(self):
        baseline = make_export()
        for q in baseline["queries"]:
            q["query_id"] = "base-secret-" + q["query_id"]
        report = run(make_export(), baseline_export_raw=baseline)
        blob = json.dumps(rag.mask_report(report))
        self.assertNotIn("base-secret-q01", blob)

    def test_masked_single_char_model_and_version(self):
        export = make_export()
        export["index"]["embedding_model"] = "x"
        export["query_embedding"] = {"model": "y", "version": "2"}
        blob = json.dumps(rag.mask_report(run(export)))
        self.assertNotIn("'x'", blob)
        self.assertNotIn("'y'", blob)
        self.assertNotIn("'2'", blob)

    def test_masked_metric_waiver_subject_not_over_redacted(self):
        export = make_export()
        for q in export["queries"]:
            q["latency_ms"] = 9000
        export["policy"]["waivers"] = [{
            "rule": "latency-budget", "subject_type": "metric",
            "subject_id": "latency_p50_ms",
            "reason": "known infra migration tracked",
            "requested_by": "alice-secret", "approved_by": "bob-secret",
            "expires_on": "2027-01-15"}]
        blob = json.dumps(rag.mask_report(run(export)))
        self.assertIn("latency_p50_ms", blob)
        self.assertNotIn("alice-secret", blob)

    def test_masked_dotted_and_spaced_ids(self):
        export = make_export()
        export["queries"][0]["query_id"] = "secret.query.01"
        export["queries"][0]["answer"]["claims"][0]["citations"] = ["ghost"]
        export["index"]["embedding_model"] = "secret model zzz"
        export["query_embedding"] = {"model": "other", "version": "2.1"}
        blob = json.dumps(rag.mask_report(run(export)))
        self.assertNotIn("secret.query.01", blob)
        self.assertNotIn("secret model zzz", blob)
        self.assertNotIn("zzz", blob)

    def test_masked_2000_queries_is_seconds(self):
        import time
        report = run(make_export(2000))
        start = time.time()
        masked = rag.mask_report(report)
        elapsed = time.time() - start
        self.assertLess(elapsed, 10,
                        f"masking 2000 queries took {elapsed:.1f}s")
        self.assertEqual(masked["summary"]["queries"], 2000)


class TestHardFloorCoverage(unittest.TestCase):
    """M1: every gate threshold has a hard floor."""

    def assert_clamped(self, field, value):
        export = make_export()
        export["policy"][field] = value
        subjects = {f["subject_id"]
                    for f in find(run(export), "policy-hard-floor")}
        self.assertIn(field, subjects)

    def test_precision_floor(self):
        self.assert_clamped("min_precision_at_primary", 0.0)

    def test_latency_budget_caps(self):
        self.assert_clamped("max_latency_p50_ms", 10 ** 9)
        self.assert_clamped("max_latency_p95_ms", 10 ** 9)

    def test_cost_budget_caps(self):
        self.assert_clamped("max_cost_per_query_usd", 10 ** 9)
        self.assert_clamped("max_total_cost_usd", 10 ** 12)

    def test_rate_caps(self):
        self.assert_clamped("max_nonrelevant_citation_rate", 1.0)
        self.assert_clamped("max_no_relevant_rate", 1.0)
        self.assert_clamped("max_duplicate_content_rate", 1.0)
        self.assert_clamped("max_near_duplicate_rate", 1.0)

    def test_index_age_cap(self):
        self.assert_clamped("max_index_age_hours", 10 ** 9)

    def test_absurd_budgets_do_not_pass_slow_expensive_export(self):
        export = make_export()
        for q in export["queries"]:
            q["latency_ms"] = 3_500_000
            q["cost_usd"] = 999
        export["policy"].update({
            "max_latency_p50_ms": 10 ** 9, "max_latency_p95_ms": 10 ** 9,
            "max_cost_per_query_usd": 10 ** 9})
        report = run(export)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("latency-budget", rules(report))
        self.assertIn("cost-budget", rules(report))
        self.assertIn("policy-hard-floor", rules(report))


class TestLeakageEvasions(unittest.TestCase):
    """M2: punctuation spacing, hash case, outside-eval metadata."""

    def test_space_before_question_mark_still_leakage(self):
        export = make_export()
        export["queries"][0]["text"] = "How do I reset my password please?"
        export["corpus"]["chunks"][2]["text"] = \
            "FAQ: how do i reset my password please ? Click settings."
        self.assertIn("eval-leakage", rules(run(export)))

    def test_hash_case_difference_still_leakage(self):
        export = make_export()
        export["queries"][0]["text_hash"] = "HASH-C01A"
        self.assertIn("eval-leakage", rules(run(export)))

    def test_contains_query_ids_outside_eval_still_leakage(self):
        export = make_export()
        export["corpus"]["chunks"][0]["metadata"] = {
            "contains_query_ids": ["outside-eval-1"]}
        self.assertIn("eval-leakage", rules(run(export)))

    def test_duplicate_hash_case_insensitive(self):
        export = make_export()
        export["corpus"]["chunks"][1]["content_hash"] = \
            export["corpus"]["chunks"][0]["content_hash"].upper()
        self.assertIn("duplicate-content", rules(run(export)))


class TestRegressionEligibleOnly(unittest.TestCase):
    """M3: eligible-only denominators; baseline retrieved validation."""

    def test_rr_delta_excludes_no_relevant_queries(self):
        export = make_export(20)
        export["baseline"] = {"label": "prev", "results": [
            {"query_id": q["query_id"],
             "retrieved": [r["chunk_id"] for r in q["retrieved"]]}
            for q in export["queries"]]}
        for q in export["queries"][4:]:
            q["relevant"] = []
        for q in export["queries"][:4]:
            q["retrieved"] = [{"chunk_id": "d01"}, {"chunk_id": "d02"}]
            q["answer"] = {"claims": [{"claim_id": "x",
                                       "citations": ["d01"]}]}
        report = run(export)
        rr = report["regression"]["per_metric"]["rr"]
        # 4 eligible queries each lose RR 1.0 -> mean -1.0 over 4,
        # not diluted by 16 no-relevant 0-0 ties.
        self.assertEqual(rr["paired_denominator"], 4)
        self.assertEqual(rr["mean_delta"], -1.0)
        self.assertEqual(report["regression"]["eligible_paired_queries"], 4)
        self.assertEqual(
            report["regression"]["excluded_no_relevant_queries"], 16)
        for metric in ("recall", "ndcg"):
            self.assertEqual(
                report["regression"]["per_metric"][metric]
                ["paired_denominator"], 4)

    def test_baseline_dangling_and_duplicate_retrieved(self):
        export = make_export()
        export["baseline"] = {"label": "prev", "results": [
            {"query_id": q["query_id"],
             "retrieved": ["ghost-base", "d01", "d01"]}
            for q in export["queries"]]}
        report = run(export)
        baseline_rules = {f["rule"] for f in report["findings"]
                          if f["subject_type"] == "baseline"}
        self.assertIn("dangling-reference", baseline_rules)
        self.assertIn("duplicate-retrieved", baseline_rules)


class TestSignTestScaling(unittest.TestCase):
    """M4: sign test scales; underflow reported as a bound."""

    def test_large_even_split_fast_and_one(self):
        import time
        start = time.time()
        p, method, display = rag.sign_test(5000, 5000)
        self.assertLess(time.time() - start, 2)
        self.assertEqual(p, 1.0)
        self.assertEqual(method, "normal_approx")

    def test_extreme_split_reports_bound_not_zero(self):
        p, method, display = rag.sign_test(10000, 0)
        self.assertEqual(display, "<1e-300")
        self.assertEqual(method, "normal_approx")

    def test_large_skew_approx_close_to_exact_direction(self):
        p, method, _ = rag.sign_test(600, 400)
        self.assertLess(p, 1e-9)
        self.assertEqual(method, "exact")  # n=1000 still exact
        p2, method2, _ = rag.sign_test(6000, 4000)
        self.assertLess(p2, 1e-80)
        self.assertEqual(method2, "normal_approx")


class TestWaiverPeopleAndReasons(unittest.TestCase):
    """M5: Unicode-aware folding; trivial reasons rejected."""

    def slow_with_waiver(self, **waiver_overrides):
        export = make_export()
        for q in export["queries"]:
            q["latency_ms"] = 9000
        waiver = {"rule": "latency-budget", "subject_type": "metric",
                  "subject_id": "latency_p50_ms",
                  "reason": "known infra migration tracked",
                  "requested_by": "alice", "approved_by": "bob",
                  "expires_on": "2027-01-15"}
        waiver.update(waiver_overrides)
        export["policy"]["waivers"] = [waiver]
        return run(export)

    def test_distinct_hebrew_names_are_distinct_people(self):
        self.assertNotEqual(rag.fold_person("דנה כהן"), "")
        self.assertFalse(rag.same_person("דנה כהן", "נועה לוי"))
        report = self.slow_with_waiver(requested_by="דנה כהן",
                                       approved_by="נועה לוי")
        self.assertNotIn("waiver-invalid", rules(report))

    def test_hebrew_first_name_vs_full_name_same_person(self):
        self.assertTrue(rag.same_person("דנה", "דנה כהן"))
        report = self.slow_with_waiver(requested_by="דנה",
                                       approved_by="דנה כהן")
        self.assertIn("waiver-invalid", rules(report))

    def test_suffix_variants_same_person(self):
        self.assertTrue(rag.same_person("alice", "alice1"))
        self.assertTrue(rag.same_person("alice", "alice smith"))
        self.assertFalse(rag.same_person("alice smith", "alice jones"))

    def test_trivial_reason_rejected(self):
        for reason in ("aaaaaaaaaaaa", "ok ok ok ok ok", "123456789012"):
            report = self.slow_with_waiver(reason=reason)
            self.assertIn("waiver-invalid", rules(report), reason)


class TestMinorsRound1(unittest.TestCase):
    def test_fingerprint_waiver_order_insensitive(self):
        waivers = [
            {"rule": "latency-budget", "subject_type": "metric",
             "subject_id": "latency_p50_ms",
             "reason": "known infra migration tracked",
             "requested_by": "alice", "approved_by": "bob",
             "expires_on": "2027-01-15"},
            {"rule": "latency-budget", "subject_type": "metric",
             "subject_id": "latency_p95_ms",
             "reason": "known infra migration tracked",
             "requested_by": "alice", "approved_by": "bob",
             "expires_on": "2027-01-15"}]
        a = make_export()
        a["policy"]["waivers"] = waivers
        b = make_export()
        b["policy"]["waivers"] = list(reversed(waivers))
        self.assertEqual(run(a)["fingerprint"], run(b)["fingerprint"])

    def test_fingerprint_includes_external_baseline(self):
        plain = run(make_export())["fingerprint"]
        with_base = run(make_export(),
                        baseline_export_raw=make_export())["fingerprint"]
        self.assertNotEqual(plain, with_base)

    def test_score_order_across_null_score(self):
        export = make_export()
        export["queries"][0]["retrieved"][0]["score"] = 0.9
        export["queries"][0]["retrieved"][1]["score"] = None
        export["queries"][0]["retrieved"][2]["score"] = 0.95
        self.assertIn("score-order", rules(run(export)))

    def test_segment_value_case_normalized(self):
        export = make_export()
        for q in export["queries"][:6]:
            q["language"] = "He"
        report = run(export)
        self.assertEqual(sorted(report["segments"]["language"]),
                         ["en", "he"])
        self.assertEqual(
            report["segments"]["language"]["he"]["queries"], 6)



class TestPolishV111(unittest.TestCase):
    """Post-PASS polish: masked leaks, waiver identity/reason, minors."""

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "rag_guard.py"), *args],
            capture_output=True, text=True, cwd=ROOT)

    def test_masked_20_segment_dotted_chunk_id(self):
        dotted = ".".join(f"seg{i:02d}secret" for i in range(20))
        export = make_export()
        export["corpus"]["chunks"].append(
            {"chunk_id": dotted, "doc_id": "doc-extra",
             "content_hash": "hash-extra", "normalized_hash": "norm-extra",
             "metadata": {"origin": "eval_query"}})
        export["corpus"]["chunk_count"] = len(export["corpus"]["chunks"])
        export["index"]["chunk_count"] = len(export["corpus"]["chunks"])
        blob = json.dumps(rag.mask_report(run(export)))
        self.assertNotIn(dotted, blob)
        self.assertNotIn("seg00secret", blob)
        self.assertNotIn("seg19secret", blob)

    def test_masked_20_segment_dotted_unknown_field(self):
        field = ".".join(f"field{i:02d}secret" for i in range(20))
        export = make_export()
        export[field] = 1
        blob = json.dumps(rag.mask_report(run(export)))
        self.assertNotIn(field, blob)
        self.assertNotIn("field00secret", blob)
        self.assertNotIn("field19secret", blob)

    def test_masked_repr_escaped_unknown_field(self):
        # Messages embed the field via !r, which escapes backslashes,
        # newlines and quotes; the escaped form must not leak either.
        for field in (r"secret\fieldzzz", "secret\nfieldzzz",
                      "secret'field\"zzz", "secret\tfieldzzz"):
            with self.subTest(field=field):
                export = make_export()
                export[field] = 1
                blob = json.dumps(rag.mask_report(run(export)))
                self.assertNotIn("fieldzzz", blob)
                self.assertNotIn("secret", blob)

    def test_initial_token_same_person(self):
        self.assertTrue(rag.same_person("Alice Smith", "A. Smith"))
        self.assertTrue(rag.same_person("A Smith", "alice smith"))
        self.assertTrue(rag.same_person("Alice Smith", "Alice S."))
        self.assertTrue(rag.same_person("Alice Smith", "A. S."))
        self.assertTrue(rag.same_person("Alice M. Smith", "A. Smith"))
        self.assertFalse(rag.same_person("Alice Smith", "Alice Jones"))
        self.assertFalse(rag.same_person("Alice Smith", "A. Jones"))
        self.assertFalse(rag.same_person("Alice Smith", "Bob Smith"))

    def test_hebrew_initial_same_person(self):
        self.assertTrue(rag.same_person("דנה כהן", "ד. כהן"))
        self.assertFalse(rag.same_person("דנה כהן", "נ. לוי"))
        self.assertFalse(rag.same_person("דנה כהן", "נועה לוי"))

    def latency_waiver_report(self, **waiver_overrides):
        export = make_export()
        for q in export["queries"]:
            q["latency_ms"] = 9000
        waiver = {"rule": "latency-budget", "subject_type": "metric",
                  "subject_id": "latency_p50_ms",
                  "reason": "known infra migration tracked",
                  "requested_by": "Alice Smith",
                  "approved_by": "Bob Jones",
                  "expires_on": "2027-01-15"}
        waiver.update(waiver_overrides)
        export["policy"]["waivers"] = [waiver]
        return run(export)

    def test_initial_approver_is_self_approval(self):
        report = self.latency_waiver_report(approved_by="A. Smith")
        self.assertIn("waiver-invalid", rules(report))
        report = self.latency_waiver_report(approved_by="Alice Jones")
        self.assertNotIn("waiver-invalid", rules(report))

    def test_filler_reasons_rejected(self):
        for reason in ("foo bar baz qux", "aaa bbb ccc ddd",
                       "lorem ipsum dolor sit", "abcd efgh ijkl mnop",
                       "abc def ghi jkl mno", "xxx yyy zzz www"):
            with self.subTest(reason=reason):
                self.assertFalse(rag.substantive_reason(reason))
                report = self.latency_waiver_report(reason=reason)
                self.assertIn("waiver-invalid", rules(report))

    def test_substantive_reasons_still_pass(self):
        for reason in ("known infra migration tracked",
                       "Hebrew corpus rebuild already scheduled",
                       "migration already scheduled",
                       "test corpus rebuild scheduled",
                       "ממתינים לבנייה מחדש של האינדקס"):
            with self.subTest(reason=reason):
                self.assertTrue(rag.substantive_reason(reason))

    def test_wilcoxon_underflow_reports_bound(self):
        w = rag.wilcoxon_signed_rank([float(i) for i in range(1, 2001)])
        self.assertEqual(w["p_approx"], 0.0)
        self.assertEqual(w["p_approx_display"], "<1e-300")

    def test_wilcoxon_far_tail_not_fake_zero(self):
        # erfc keeps the tail accurate where erf saturated to p = 0.
        w = rag.wilcoxon_signed_rank([float(i) for i in range(1, 101)])
        self.assertGreater(w["p_approx"], 0.0)
        self.assertLess(w["p_approx"], 1e-15)
        self.assertNotEqual(w["p_approx_display"], "<1e-300")

    def test_origin_corpus_case_insensitive(self):
        for origin in ("corpus", "Corpus", "CORPUS", " corpus "):
            with self.subTest(origin=origin):
                export = make_export()
                export["corpus"]["chunks"][0]["metadata"] = {
                    "origin": origin}
                self.assertNotIn("eval-leakage", rules(run(export)))
        export = make_export()
        export["corpus"]["chunks"][0]["metadata"] = {
            "origin": "Eval_Query"}
        self.assertIn("eval-leakage", rules(run(export)))

    def test_masked_cli_unknown_policy_field_not_in_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            policy = Path(td) / "policy.json"
            policy.write_text(json.dumps({"secret_policy_field_zzz": 1}))
            for command in ("check", "fingerprint"):
                with self.subTest(command=command):
                    proc = self.cli(command, "examples/healthy.json",
                                    "--policy", str(policy), "--masked")
                    self.assertEqual(proc.returncode, 2)
                    self.assertNotIn("secret_policy_field_zzz",
                                     proc.stderr)
                    self.assertIn("<redacted-value>", proc.stderr)
            proc = self.cli("check", "examples/healthy.json",
                            "--policy", str(policy))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("secret_policy_field_zzz", proc.stderr)


if __name__ == "__main__":
    unittest.main()
