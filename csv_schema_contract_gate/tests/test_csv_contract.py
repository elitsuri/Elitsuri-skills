#!/usr/bin/env python3
"""Tests for csv_contract. Run: python3 -m unittest discover -s tests -v"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import csv_contract as cc  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "csv_contract.py"

SCHEMA = {
    "name": "orders", "version": "1",
    "columns": [
        {"name": "id", "type": "int", "unique": True, "min": 1},
        {"name": "email", "type": "email", "unique": True,
         "unique_case_insensitive": True},
        {"name": "amount", "type": "decimal", "min": 0, "max": 10000},
        {"name": "status", "type": "string",
         "enum": ["new", "paid", "shipped"]},
        {"name": "note", "type": "string", "required": False,
         "nullable": True, "max_length": 10},
    ],
    "min_rows": 1,
}
GOOD = ("id,email,amount,status,note\n"
        "1,a@example.com,10.50,new,hi\n"
        "2,b@example.com,20,paid,\n")


def run_validate(csv_text, schema=None, **kw):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "data.csv"
        p.write_bytes(csv_text.encode("utf-8"))
        header, rows, ragged = cc.read_csv(str(p), kw.get("delimiter", ","))
        return cc.validate_csv(header, rows, ragged,
                               cc.validate_schema(schema or SCHEMA),
                               kw.get("max_errors", 100))


def rules(result):
    return {e["rule"] for e in result["errors"]}


class ValidateTests(unittest.TestCase):
    def test_good_file_passes(self):
        r = run_validate(GOOD)
        self.assertEqual(r["decision"], "PASS", r)
        self.assertEqual(r["rows"], 2)

    def test_type_mismatch_and_masking(self):
        r = run_validate(GOOD.replace("1,a@", "x,a@"))
        self.assertIn("TYPE_MISMATCH", rules(r))
        self.assertNotIn("a@example.com", json.dumps(r))

    def test_strict_int_and_float(self):
        for bad in ("1.0", "1e3", "nan", "inf", " 1x"):
            r = run_validate(GOOD.replace("1,a@", f"{bad},a@"))
            self.assertIn("TYPE_MISMATCH", rules(r), bad)

    def test_bad_email_date_uuid_bool(self):
        schema = {"columns": [{"name": "d", "type": "date"},
                              {"name": "u", "type": "uuid"},
                              {"name": "b", "type": "bool"}]}
        r = run_validate("d,u,b\n2026-02-30,not-a-uuid,maybe\n", schema)
        self.assertEqual(r["total_errors"], 3)

    def test_missing_and_extra_columns(self):
        r = run_validate("id,email,amount,status\n1,a@example.com,1,new\n")
        self.assertEqual(r["decision"], "PASS")  # note is optional
        r = run_validate("email,amount,status\nx@example.com,1,new\n")
        self.assertIn("MISSING_COLUMN", rules(r))
        r = run_validate(GOOD.replace("note", "surprise"))
        self.assertIn("EXTRA_COLUMN", rules(r))
        schema = dict(SCHEMA, allow_extra_columns=True)
        r = run_validate(GOOD.replace("note", "surprise"), schema)
        self.assertEqual(r["decision"], "PASS_WITH_WARNINGS")

    def test_null_enum_range_length_pattern(self):
        r = run_validate("id,email,amount,status,note\n"
                         "1,,99999,bogus,this-note-is-too-long\n")
        self.assertTrue({"NULL_NOT_ALLOWED", "ABOVE_MAX", "ENUM_VIOLATION",
                         "TOO_LONG"} <= rules(r), r)
        schema = {"columns": [{"name": "code", "type": "string",
                               "pattern": "[A-Z]{2}-\\d{3}"}]}
        self.assertIn("PATTERN_MISMATCH", rules(run_validate("code\nabc\n", schema)))
        self.assertEqual(run_validate("code\nAB-123\n", schema)["decision"], "PASS")

    def test_unique_and_case_insensitive(self):
        r = run_validate(GOOD + "1,A@EXAMPLE.COM,5,new,x\n")
        dupes = [e for e in r["errors"] if e["rule"] == "DUPLICATE_VALUE"]
        self.assertEqual(len(dupes), 2)  # id and email

    def test_composite_unique(self):
        schema = {"columns": [{"name": "a", "type": "int"},
                              {"name": "b", "type": "int"}],
                  "composite_unique": [["a", "b"]]}
        r = run_validate("a,b\n1,2\n1,3\n1,2\n", schema)
        self.assertIn("DUPLICATE_COMPOSITE", rules(r))

    def test_ragged_and_row_bounds(self):
        r = run_validate(GOOD + "3,only-two\n")
        self.assertIn("RAGGED_ROW", rules(r))
        r = run_validate("id,email,amount,status,note\n")
        self.assertIn("TOO_FEW_ROWS", rules(r))

    def test_null_tokens_and_whitespace_warning(self):
        schema = {"columns": [{"name": "a", "type": "int", "nullable": True}],
                  "null_tokens": ["", "NULL", "N/A"]}
        self.assertEqual(run_validate("a\nNULL\nN/A\n5\n", schema)["decision"], "PASS")
        r = run_validate(GOOD.replace(",hi", ", hi"))
        self.assertEqual(r["decision"], "PASS_WITH_WARNINGS")

    def test_max_errors_truncation_counts_total(self):
        bad = "id,email,amount,status,note\n" + "".join(
            f"x{i},bad,1,new,\n" for i in range(10))
        r = run_validate(bad, max_errors=3)
        self.assertEqual(r["errors_shown"], 3)
        self.assertTrue(r["errors_truncated"])
        self.assertGreater(r["total_errors"], 3)

    def test_delimiter_and_bom_and_quoting(self):
        r = run_validate("id;email;amount;status;note\n"
                         "1;a@example.com;1;new;\"x;y\"\n", delimiter=";")
        self.assertEqual(r["decision"], "PASS", r)
        r = run_validate("\ufeff" + GOOD)
        self.assertEqual(r["decision"], "PASS", r)


class SchemaValidationTests(unittest.TestCase):
    def test_strict_schema(self):
        for bad in ({"columns": [{"name": "a", "typo": 1}]},
                    {"columns": [{"name": "a", "type": "integer"}]},
                    {"columns": [{"name": "a"}, {"name": "a"}]},
                    {"columns": [{"name": "a", "min": 5, "max": 1, "type": "int"}]},
                    {"columns": [{"name": "a", "min": 1}]},  # min on string
                    {"columns": [{"name": "a", "pattern": "([bad"}]},
                    {"columns": [{"name": "a", "enum": []}]},
                    {"columns": [{"name": "a"}], "min_rows": True},
                    {"columns": [{"name": "a"}], "composite_unique": [["a", "zz"]]},
                    {"columns": []},
                    {"columns": [{"name": "a"}], "surprise": 1}):
            with self.assertRaises(cc.GateError, msg=str(bad)):
                cc.validate_schema(bad)

    def test_read_csv_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for name, text in (("empty.csv", ""), ("dup.csv", "a,a\n1,2\n"),
                               ("quote.csv", 'a\n"unterminated\n')):
                p = d / name
                p.write_text(text, encoding="utf-8")
                with self.assertRaises(cc.GateError, msg=name):
                    cc.read_csv(str(p))
            with self.assertRaises(cc.GateError):
                cc.read_csv(str(d / "missing.csv"))


class ProfileDiffTests(unittest.TestCase):
    def test_profile_privacy_and_stats(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.csv"
            p.write_text("id,secret,when\n1,hunter2,2026-01-01\n2,,2026-01-03\n",
                         encoding="utf-8")
            header, rows, ragged = cc.read_csv(str(p))
            prof = cc.profile_csv(header, rows, ragged)
            self.assertNotIn("max", prof["columns"]["when"])  # ranges opt-in
            prof = cc.profile_csv(header, rows, ragged, show_ranges=True)
            self.assertNotIn("hunter2", json.dumps(prof))
            self.assertEqual(prof["columns"]["id"]["inferred_type"], "int")
            self.assertEqual(prof["columns"]["secret"]["nulls"], 1)
            self.assertEqual(prof["columns"]["secret"]["null_rate"], 0.5)
            self.assertEqual(prof["columns"]["when"]["max"], "2026-01-03")

    def test_diff_breaking_vs_compatible(self):
        old = {"columns": [{"name": "id", "type": "int"},
                           {"name": "s", "type": "string", "enum": ["a", "b"],
                            "nullable": True}]}
        same = cc.diff_schemas(old, json.loads(json.dumps(old)))
        self.assertEqual(same["decision"], "IDENTICAL")
        widened = {"columns": [{"name": "id", "type": "decimal"},
                               {"name": "s", "type": "string",
                                "enum": ["a", "b", "c"], "nullable": True},
                               {"name": "extra", "required": False,
                                "nullable": True}]}
        self.assertEqual(cc.diff_schemas(old, widened)["decision"], "COMPATIBLE")
        breaking = {"columns": [{"name": "id", "type": "string"},
                                {"name": "s", "type": "string",
                                 "enum": ["a"]}]}
        # id int->string is widening; s enum removal + nullable loss break
        r = cc.diff_schemas(old, breaking)
        self.assertEqual(r["decision"], "BREAKING")
        self.assertGreaterEqual(len(r["breaking"]), 2)
        removed = {"columns": [{"name": "id", "type": "int"}]}
        self.assertEqual(cc.diff_schemas(old, removed)["decision"], "BREAKING")

    def test_fingerprint_stable_and_sensitive(self):
        a = cc.fingerprint({"columns": [{"name": "x", "type": "int"}]})
        b = cc.fingerprint({"columns": [{"type": "int", "name": "x"}]})
        c = cc.fingerprint({"columns": [{"name": "x", "type": "string"}]})
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, timeout=30)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "schema.json").write_text(json.dumps(SCHEMA), encoding="utf-8")
            (d / "good.csv").write_text(GOOD, encoding="utf-8")
            (d / "bad.csv").write_text(GOOD.replace("paid", "bogus"),
                                       encoding="utf-8")
            ok = self.run_cli("validate", str(d / "good.csv"),
                              "--schema", str(d / "schema.json"), "--json")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(json.loads(ok.stdout)["decision"], "PASS")
            bad = self.run_cli("validate", str(d / "bad.csv"),
                               "--schema", str(d / "schema.json"))
            self.assertEqual(bad.returncode, 3)
            self.assertEqual(self.run_cli("validate", "--bogus").returncode, 1)
            self.assertEqual(self.run_cli(
                "validate", str(d / "nope.csv"),
                "--schema", str(d / "schema.json")).returncode, 1)
            fp = self.run_cli("fingerprint", str(d / "schema.json"))
            self.assertEqual(fp.returncode, 0)
            self.assertEqual(len(fp.stdout.strip()), 64)


if __name__ == "__main__":
    unittest.main()


class ReviewerRegressionTests(unittest.TestCase):
    def test_decimal_bounds_exact(self):
        schema = {"columns": [{"name": "a", "type": "decimal",
                               "min": 0.1, "max": 0.3}]}
        self.assertEqual(run_validate("a\n0.1\n0.3\n", schema)["decision"], "PASS")
        self.assertIn("BELOW_MIN", rules(run_validate("a\n0.09\n", schema)))

    def test_uniqueness_on_normalized_value(self):
        cases = [
            ({"name": "a", "type": "int", "unique": True}, "a\n01\n1\n"),
            ({"name": "a", "type": "decimal", "unique": True}, "a\n1.0\n1.00\n"),
            ({"name": "a", "type": "bool", "unique": True}, "a\ntrue\nyes\n"),
            ({"name": "a", "type": "uuid", "unique": True},
             "a\n123E4567-E89B-12D3-A456-426614174000\n"
             "123e4567-e89b-12d3-a456-426614174000\n"),
        ]
        for col, text in cases:
            r = run_validate(text, {"columns": [col]})
            self.assertIn("DUPLICATE_VALUE", rules(r), text)

    def test_fail_open_schema_rejected(self):
        with self.assertRaises(cc.GateError):
            cc.validate_schema({"columns": [
                {"name": "e", "type": "email", "unique_case_insensitive": True}]})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text('{"columns": [{"name": "a"}], "columns": [{"name": "b"}]}',
                         encoding="utf-8")
            with self.assertRaises(cc.GateError):
                cc.load_schema(str(p))
            p.write_bytes(b'\xef\xbb\xbf{"columns": [{"name": "a"}]}')
            self.assertEqual(cc.load_schema(str(p))["columns"][0]["name"], "a")
        schema = {"columns": [{"name": "a", "type": "int"},
                              {"name": "b", "type": "int", "required": False}],
                  "composite_unique": [["a", "b"]]}
        self.assertIn("MISSING_COLUMN", rules(run_validate("a\n1\n", schema)))

    def test_diff_never_identical_when_changed(self):
        base = {"columns": [{"name": "a", "type": "int"},
                            {"name": "s", "enum": ["x"]}]}
        variants = [
            {"columns": [{"name": "a", "type": "int"}, {"name": "s"}]},
            {"columns": [{"name": "s", "enum": ["x"]}, {"name": "a", "type": "int"}]},
            dict(base, allow_extra_columns=True),
            dict(base, null_tokens=["", "NULL"]),
            {"columns": [{"name": "a", "type": "int", "min": -5},
                         {"name": "s", "enum": ["x"]}]},
        ]
        for v in variants:
            self.assertNotEqual(cc.diff_schemas(base, v)["decision"], "IDENTICAL", v)
        ci = {"columns": [{"name": "a", "type": "int", "unique": True,
                           "unique_case_insensitive": True},
                          {"name": "s", "enum": ["x"]}]}
        base_u = {"columns": [{"name": "a", "type": "int", "unique": True},
                              {"name": "s", "enum": ["x"]}]}
        self.assertEqual(cc.diff_schemas(base_u, ci)["decision"], "BREAKING")
        date_old = {"columns": [{"name": "d", "type": "date"}]}
        dt_new = {"columns": [{"name": "d", "type": "datetime"}]}
        self.assertEqual(cc.diff_schemas(date_old, dt_new)["decision"], "BREAKING")

    def test_privacy_mask_and_profile(self):
        self.assertEqual(cc.mask("7"), "***(1 chars)")
        self.assertNotIn("7", cc.mask("7"))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.csv"
            p.write_text("salary,dob\n123456,1990-05-17\n", encoding="utf-8")
            header, rows, ragged = cc.read_csv(str(p))
            prof = cc.profile_csv(header, rows, ragged)
            self.assertNotIn("123456", json.dumps(prof))
            self.assertNotIn("1990-05-17", json.dumps(prof))

    def test_trailing_empty_fields_row_kept(self):
        schema = {"columns": [{"name": "a", "nullable": True},
                              {"name": "b", "nullable": True}],
                  "min_rows": 2}
        self.assertEqual(run_validate("a,b\n1,2\n,\n", schema)["rows"], 2)
        self.assertEqual(run_validate("a,b\n1,2\n\n", schema)["rows"], 1)

    def test_strict_type_spellings(self):
        bad = [("url", "http://exa mple.com"), ("url", "http://.com"),
               ("url", "https://x.y:badport/p"), ("email", "a..b@x..y"),
               ("email", "a@-.-"), ("uuid", "{123e4567-e89b-12d3-a456-426614174000}"),
               ("int", "١٢٣"), ("datetime", "20260101T120000"),
               ("datetime", "2026-W01-1T12:00:00")]
        for type_name, value in bad:
            with self.assertRaises(ValueError, msg=(type_name, value)):
                cc.parse_value(value, type_name)

    def test_fingerprint_semantic_canonical(self):
        a = cc.fingerprint({"columns": [{"name": "x", "type": "int", "min": 1,
                                         "enum": ["b", "a"]}]})
        b = cc.fingerprint({"allow_extra_columns": False, "null_tokens": [""],
                            "columns": [{"name": "x", "type": "int", "min": 1.0,
                                         "required": True, "nullable": False,
                                         "unique": False,
                                         "unique_case_insensitive": False,
                                         "enum": ["a", "b"]}]})
        self.assertEqual(a, b)

    def test_warnings_truncation_reported(self):
        schema = {"columns": [{"name": "a"}]}
        text = "a\n" + "".join(f" x{i} \n" for i in range(10))
        r = run_validate(text, schema, max_errors=3)
        self.assertEqual(r["total_warnings"], 10)
        self.assertTrue(r["warnings_truncated"])


class Round2RegressionTests(unittest.TestCase):
    def test_signed_zero_and_decimal_precision_uniqueness(self):
        for type_name, text in (("decimal", "a\n-0.00\n0.00\n"),
                                ("float", "a\n-0.0\n0.0\n")):
            schema = {"columns": [{"name": "a", "type": type_name, "unique": True}]}
            self.assertIn("DUPLICATE_VALUE", rules(run_validate(text, schema)), text)
        schema = {"columns": [{"name": "a", "type": "decimal", "unique": True}]}
        text = ("a\n123456789012345678901234567890.1\n"
                "123456789012345678901234567890.2\n")
        self.assertEqual(run_validate(text, schema)["decision"], "PASS")
        big = run_validate("a\n1e100000\n2e100000\n", schema)
        self.assertEqual(big["decision"], "PASS")

    def test_datetime_same_instant_duplicate(self):
        schema = {"columns": [{"name": "t", "type": "datetime", "unique": True}]}
        text = "t\n2026-01-01T12:00:00+02:00\n2026-01-01T10:00:00Z\n"
        self.assertIn("DUPLICATE_VALUE", rules(run_validate(text, schema)))

    def test_single_column_trailing_empty_row(self):
        schema = {"columns": [{"name": "a"}]}
        r = run_validate('a\nx\n""\n', schema)
        self.assertEqual(r["rows"], 2)
        self.assertIn("NULL_NOT_ALLOWED", rules(r))

    def test_no_traceback_inputs(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.csv"
            p.write_text("a\n1\n", encoding="utf-8")
            with self.assertRaises(cc.GateError):
                cc.read_csv(str(p), encoding="base64_codec")
        schema = {"columns": [{"name": "a", "type": "int", "min": 10 ** 400}]}
        self.assertEqual(cc.validate_schema(schema)["columns"][0]["min"], 10 ** 400)

    def test_email_uniqueness_respects_flag_and_null_tokens_empty(self):
        schema = {"columns": [{"name": "e", "type": "email", "unique": True}]}
        self.assertEqual(run_validate("e\nA@x.com\na@x.com\n", schema)["decision"],
                         "PASS")
        schema2 = {"columns": [{"name": "a", "type": "string"}],
                   "null_tokens": []}
        self.assertEqual(run_validate('a\n""\n', schema2)["decision"], "PASS")

    def test_diff_order_and_enum_normalization(self):
        old = {"columns": [{"name": "a", "type": "int", "enum": ["01"]},
                           {"name": "b", "type": "int"}],
               "composite_unique": [["a", "b"]]}
        new = {"columns": [{"name": "a", "type": "int", "enum": ["1"]},
                           {"name": "b", "type": "int"}],
               "composite_unique": [["b", "a"]]}
        self.assertNotEqual(cc.diff_schemas(old, new)["decision"], "BREAKING")
        self.assertEqual(cc.fingerprint(old), cc.fingerprint(new))

    def test_url_shapes(self):
        for ok in ("https://[::1]/x", "https://example.com./x",
                   "https://sub.example.co.uk:8443/p"):
            self.assertEqual(cc.parse_value(ok, "url"), ok)
        for bad in ("http://999.999.999.999", "https://example.com:0/"):
            with self.assertRaises(ValueError, msg=bad):
                cc.parse_value(bad, "url")


class Round3RegressionTests(unittest.TestCase):
    def test_null_token_addition_is_breaking(self):
        old = {"columns": [{"name": "s"}]}
        new = {"columns": [{"name": "s"}], "null_tokens": ["", "N/A"]}
        self.assertEqual(cc.diff_schemas(old, new)["decision"], "BREAKING")
        nullable = {"columns": [{"name": "s", "nullable": True}],
                    "null_tokens": ["", "N/A"]}
        old_nullable = {"columns": [{"name": "s", "nullable": True}]}
        self.assertEqual(cc.diff_schemas(old_nullable, nullable)["decision"],
                         "COMPATIBLE")

    def test_huge_json_int_and_duplicate_composite_group(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text('{"columns":[{"name":"a","type":"int","min":1'
                         + "0" * 5000 + "}]}", encoding="utf-8")
            with self.assertRaises(cc.GateError):
                cc.load_schema(str(p))
        with self.assertRaises(cc.GateError):
            cc.validate_schema({"columns": [{"name": "a"}, {"name": "b"}],
                                "composite_unique": [["a", "b"], ["b", "a"]]})

    def test_enum_diff_message_original_spelling_and_localhost(self):
        old = {"columns": [{"name": "a", "type": "decimal", "enum": ["1.50"]}]}
        new = {"columns": [{"name": "a", "type": "decimal", "enum": ["2.50"]}]}
        r = cc.diff_schemas(old, new)
        self.assertIn("1.50", " ".join(r["breaking"]))
        self.assertEqual(cc.parse_value("https://localhost:8000/x", "url"),
                         "https://localhost:8000/x")
        with self.assertRaises(ValueError):
            cc.parse_value("2026-01-01T12:00:00+02:60", "datetime")
