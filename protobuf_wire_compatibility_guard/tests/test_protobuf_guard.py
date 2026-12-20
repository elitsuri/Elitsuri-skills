import datetime
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "protobuf_guard.py")
spec = importlib.util.spec_from_file_location("protobuf_guard", SCRIPT)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

AS_OF = datetime.date(2026, 1, 1)


def run(old, new, pol=None):
    old_s = g.parse_schema(old)
    new_s = g.parse_schema(new)
    p = g.validate_policy(pol) if pol is not None else g.default_policy()
    rep = g.Report()
    disabled, overrides = g.policy_weakening_findings(rep, p)
    g.validate_schema(rep, old_s, "old", p)
    g.validate_schema(rep, new_s, "new", p)
    g.compare_schemas(rep, old_s, new_s, p)
    verdict = g.finalize(rep, p, AS_OF, disabled, overrides)
    return verdict, rep


def checks(rep):
    return {f["check"] for f in rep.findings}


def sev_of(rep, check):
    return [f["severity"] for f in rep.findings if f["check"] == check]


def M(body, syntax="proto3", package="p", extra=""):
    return (f'syntax = "{syntax}";\npackage {package};\n'
            f"message M {{\n{body}\n}}\n{extra}\n")


def field_case(old_field, new_field, extra="", syntax="proto3"):
    return run(M(old_field, syntax=syntax, extra=extra),
               M(new_field, syntax=syntax, extra=extra))


class ParserTests(unittest.TestCase):
    def test_comments(self):
        s = g.parse_schema('// hi\nsyntax = "proto3"; /* block\n*/ package p; message M { int32 a = 1; }')
        self.assertIn("p.M", s.messages)

    def test_string_escapes_json_name(self):
        s = g.parse_schema(M(r'string a = 1 [json_name = "x\"y\\z"];'))
        self.assertEqual(s.messages["p.M"].fields[0].json_name, 'x"y\\z')

    def test_empty_semicolons(self):
        s = g.parse_schema('syntax="proto3"; package p;; message M { ; int32 a = 1;; } ;')
        self.assertEqual(len(s.messages["p.M"].fields), 1)

    def test_nested_types(self):
        s = g.parse_schema(M("message Inner { int32 a = 1; } Inner inner = 1;"))
        self.assertIn("p.M.Inner", s.messages)
        self.assertEqual(s.messages["p.M"].fields[0].resolved, "p.M.Inner")

    def test_nested_enum_and_relative_resolution(self):
        s = g.parse_schema(M("enum E { E_UNSPEC = 0; } E e = 1;"))
        self.assertEqual(s.messages["p.M"].fields[0].resolved, "p.M.E")

    def test_outer_scope_resolution(self):
        s = g.parse_schema('syntax="proto3"; package p; message A { int32 x = 1; } '
                           'message B { message C { A a = 1; } }')
        self.assertEqual(s.messages["p.B.C"].fields[0].resolved, "p.A")

    def test_leading_dot_resolution(self):
        s = g.parse_schema(M(".p.M other = 1;"))
        self.assertEqual(s.messages["p.M"].fields[0].resolved, "p.M")

    def test_oneof(self):
        s = g.parse_schema(M("oneof choice { string a = 1; int32 b = 2; }"))
        self.assertEqual([f.oneof for f in s.messages["p.M"].fields],
                         ["choice", "choice"])

    def test_map_field(self):
        s = g.parse_schema(M("map<string, int64> counts = 1;"))
        f = s.messages["p.M"].fields[0]
        self.assertTrue(f.is_map)
        self.assertEqual((f.map_key, f.map_value), ("string", "int64"))

    def test_reserved_max(self):
        s = g.parse_schema(M("reserved 10 to max;"))
        self.assertEqual(s.messages["p.M"].reserved_ranges,
                         [(10, g.MAX_FIELD_NUMBER)])

    def test_enum_negative_and_reserved_negative(self):
        s = g.parse_schema('syntax="proto3"; package p; enum E { Z = 0; NEG = -1; '
                           'reserved -5 to -2; reserved "OLD"; }')
        self.assertEqual(s.enums["p.E"].values[1]["number"], -1)
        self.assertEqual(s.enums["p.E"].reserved_ranges, [(-5, -2)])

    def test_allow_alias(self):
        s = g.parse_schema('syntax="proto3"; package p; enum E { option allow_alias = true; Z = 0; A = 1; B = 1; }')
        self.assertTrue(s.enums["p.E"].allow_alias)

    def test_service_stream_and_body(self):
        s = g.parse_schema('syntax="proto3"; package p; message Q {} message R {} '
                           'service S { rpc Call (stream Q) returns (R) { option deprecated = true; } }')
        rpc = s.services["p.S"].rpcs[0]
        self.assertTrue(rpc["request_stream"])
        self.assertFalse(rpc["response_stream"])

    def test_custom_option_aggregate(self):
        s = g.parse_schema('syntax="proto3"; package p; option (my.opt) = { a: 1 b: "x" c { d: 2 } }; '
                           'message M { int32 a = 1 [(my.field) = { x: 1 }]; }')
        self.assertIn("p.M", s.messages)

    def test_import_public_weak(self):
        s = g.parse_schema('syntax="proto3"; package p; import public "a.proto"; '
                           'import weak "b.proto"; message M {}')
        self.assertEqual(s.imports, ["a.proto", "b.proto"])

    def test_proto2_default_and_required(self):
        s = g.parse_schema(M('required int32 a = 1 [default = 42];', syntax="proto2"))
        f = s.messages["p.M"].fields[0]
        self.assertEqual(f.label, "required")
        self.assertEqual(f.default, ("number", "42"))

    def test_hex_field_number(self):
        s = g.parse_schema(M("int32 a = 0x10;"))
        self.assertEqual(s.messages["p.M"].fields[0].number, 16)

    def test_extensions_range_proto2(self):
        s = g.parse_schema(M("extensions 100 to 199;", syntax="proto2"))
        self.assertEqual(s.messages["p.M"].extensions_ranges, [(100, 199)])

    def test_adjacent_string_concat(self):
        s = g.parse_schema(M('string a = 1 [json_name = "x" "y"];'))
        self.assertEqual(s.messages["p.M"].fields[0].json_name, "xy")


HOSTILE = {
    "unterminated_string": 'syntax = "proto3;',
    "unterminated_comment": 'syntax = "proto3"; /* oops',
    "unterminated_brace": 'syntax="proto3"; package p; message M { int32 a = 1;',
    "edition": 'edition = "2023"; package p; message M {}',
    "extend_block": 'syntax="proto2"; package p; message M { extensions 1 to 10; } extend M { optional int32 a = 1; }',
    "group": 'syntax="proto2"; package p; message M { optional group G = 1 { optional int32 a = 2; } }',
    "unknown_top_level": 'syntax="proto3"; package p; frobnicate M {}',
    "huge_int": 'syntax="proto3"; package p; message M { int32 a = 99999999999999999999999999999999999999999999; }',
    "bad_syntax_value": 'syntax = "proto4"; package p; message M {}',
    "duplicate_syntax": 'syntax="proto3"; syntax="proto3"; package p; message M {}',
    "duplicate_package": 'syntax="proto3"; package p; package q; message M {}',
    "missing_semicolon": 'syntax="proto3"; package p; message M { int32 a = 1 }',
    "bad_escape": r'syntax="proto3"; package p; message M { string a = 1 [json_name = "\q"]; }',
    "garbage_char": 'syntax="proto3"; package p; message M { int32 a = 1; } @',
}


def _hostile_test(text):
    def t(self):
        with self.assertRaises(g.InputError):
            g.parse_schema(text)
    return t


for _name, _text in HOSTILE.items():
    setattr(ParserTests, f"test_hostile_{_name}", _hostile_test(_text))


class ParserLimitTests(unittest.TestCase):
    def test_deep_nesting(self):
        text = 'syntax="proto3"; package p; ' + "".join(
            f"message M{i} {{ " for i in range(80)) + "}" * 80
        with self.assertRaises(g.InputError):
            g.parse_schema(text)


class ValidationTests(unittest.TestCase):
    def validate(self, text, pol=None):
        s = g.parse_schema(text)
        p = g.validate_policy(pol) if pol else g.default_policy()
        rep = g.Report()
        g.validate_schema(rep, s, "new", p)
        return rep

    def test_duplicate_field_number(self):
        rep = self.validate(M("int32 a = 1; string b = 1;"))
        self.assertIn("DUPLICATE_FIELD_NUMBER", checks(rep))

    def test_duplicate_field_name(self):
        rep = self.validate(M("int32 a = 1; string a = 2;"))
        self.assertIn("DUPLICATE_FIELD_NAME", checks(rep))

    def test_implicit_json_name_collision(self):
        rep = self.validate(M("int32 foo_bar = 1; int32 fooBar = 2;"))
        self.assertIn("DUPLICATE_JSON_NAME", checks(rep))

    def test_explicit_json_name_collision(self):
        rep = self.validate(M('int32 a = 1 [json_name="x"]; int32 b = 2 [json_name="x"];'))
        self.assertIn("DUPLICATE_JSON_NAME", checks(rep))

    def test_field_number_zero(self):
        self.assertIn("INVALID_FIELD_NUMBER", checks(self.validate(M("int32 a = 0;"))))

    def test_field_number_negative(self):
        self.assertIn("INVALID_FIELD_NUMBER", checks(self.validate(M("int32 a = -3;"))))

    def test_field_number_protobuf_reserved(self):
        self.assertIn("INVALID_FIELD_NUMBER", checks(self.validate(M("int32 a = 19000;"))))
        self.assertIn("INVALID_FIELD_NUMBER", checks(self.validate(M("int32 a = 19999;"))))

    def test_field_number_too_big(self):
        self.assertIn("INVALID_FIELD_NUMBER",
                      checks(self.validate(M("int32 a = 536870912;"))))

    def test_field_number_max_ok(self):
        self.assertNotIn("INVALID_FIELD_NUMBER",
                         checks(self.validate(M("int32 a = 536870911;"))))

    def test_reserved_overlap_number(self):
        self.assertIn("RESERVED_OVERLAP",
                      checks(self.validate(M("int32 a = 5; reserved 5;"))))

    def test_reserved_overlap_name(self):
        self.assertIn("RESERVED_OVERLAP",
                      checks(self.validate(M('int32 a = 5; reserved "a";'))))

    def test_invalid_reserved_range(self):
        self.assertIn("INVALID_RESERVED_RANGE",
                      checks(self.validate(M("reserved 9 to 4;"))))

    def test_overlapping_reserved_ranges(self):
        self.assertIn("RESERVED_OVERLAP",
                      checks(self.validate(M("reserved 4 to 8, 6 to 9;"))))

    def test_map_key_float(self):
        self.assertIn("INVALID_MAP_KEY", checks(self.validate(M("map<float, int32> m = 1;"))))

    def test_map_key_bytes(self):
        self.assertIn("INVALID_MAP_KEY", checks(self.validate(M("map<bytes, int32> m = 1;"))))

    def test_map_key_message(self):
        self.assertIn("INVALID_MAP_KEY", checks(self.validate(M("map<M, int32> m = 1;"))))

    def test_required_in_proto3(self):
        self.assertIn("INVALID_LABEL", checks(self.validate(M("required int32 a = 1;"))))

    def test_repeated_in_oneof(self):
        self.assertIn("INVALID_LABEL",
                      checks(self.validate(M("oneof o { repeated int32 a = 1; }"))))

    def test_optional_in_oneof(self):
        self.assertIn("INVALID_LABEL",
                      checks(self.validate(M("oneof o { optional int32 a = 1; }"))))

    def test_map_in_oneof(self):
        self.assertIn("INVALID_LABEL",
                      checks(self.validate(M("oneof o { map<string,int32> a = 1; }"))))

    def test_repeated_map(self):
        self.assertIn("INVALID_LABEL",
                      checks(self.validate(M("repeated map<string,int32> a = 1;"))))

    def test_packed_on_string(self):
        self.assertIn("INVALID_OPTION_VALUE",
                      checks(self.validate(M("repeated string a = 1 [packed=true];"))))

    def test_packed_on_singular(self):
        self.assertIn("INVALID_OPTION_VALUE",
                      checks(self.validate(M("int32 a = 1 [packed=true];"))))

    def test_default_in_proto3(self):
        self.assertIn("INVALID_OPTION_VALUE",
                      checks(self.validate(M("int32 a = 1 [default=3];"))))

    def test_default_type_mismatch(self):
        rep = self.validate(M('optional string a = 1 [default=3];', syntax="proto2"))
        self.assertIn("INVALID_OPTION_VALUE", checks(rep))

    def test_default_enum_unknown_value(self):
        rep = self.validate(M("optional E a = 1 [default=NOPE];", syntax="proto2",
                              extra="enum E { Z = 0; }"))
        self.assertIn("INVALID_OPTION_VALUE", checks(rep))

    def test_enum_first_nonzero_proto3(self):
        rep = self.validate('syntax="proto3"; package p; enum E { A = 1; }')
        self.assertIn("ENUM_FIRST_VALUE_NONZERO", checks(rep))

    def test_enum_first_nonzero_proto2_ok(self):
        rep = self.validate('syntax="proto2"; package p; enum E { A = 1; }')
        self.assertNotIn("ENUM_FIRST_VALUE_NONZERO", checks(rep))

    def test_duplicate_enum_number_no_alias(self):
        rep = self.validate('syntax="proto3"; package p; enum E { Z=0; A=1; B=1; }')
        self.assertIn("DUPLICATE_ENUM_VALUE_NUMBER", checks(rep))

    def test_duplicate_enum_number_with_alias_ok(self):
        rep = self.validate('syntax="proto3"; package p; enum E { option allow_alias=true; Z=0; A=1; B=1; }')
        self.assertNotIn("DUPLICATE_ENUM_VALUE_NUMBER", checks(rep))

    def test_duplicate_enum_name(self):
        rep = self.validate('syntax="proto3"; package p; enum E { Z=0; Z=1; }')
        self.assertIn("DUPLICATE_ENUM_VALUE_NAME", checks(rep))

    def test_empty_enum(self):
        rep = self.validate('syntax="proto3"; package p; enum E {}')
        self.assertIn("EMPTY_ENUM", checks(rep))

    def test_enum_reserved_overlap(self):
        rep = self.validate('syntax="proto3"; package p; enum E { Z=0; A=1; reserved 1; }')
        self.assertIn("ENUM_RESERVED_OVERLAP", checks(rep))

    def test_unresolved_type_warning(self):
        rep = self.validate(M("Missing a = 1;"))
        self.assertEqual(sev_of(rep, "UNRESOLVED_TYPE"), ["warning"])

    def test_unresolved_type_breaking_policy(self):
        rep = self.validate(M("Missing a = 1;"), {"unresolved_types": "breaking"})
        self.assertEqual(sev_of(rep, "UNRESOLVED_TYPE"), ["breaking"])

    def test_well_known_type_resolves(self):
        rep = self.validate(M("google.protobuf.Timestamp a = 1;"))
        self.assertNotIn("UNRESOLVED_TYPE", checks(rep))

    def test_rpc_enum_type_mismatch(self):
        rep = self.validate('syntax="proto3"; package p; enum E { Z=0; } message Q {} '
                            'service S { rpc C (E) returns (Q); }')
        self.assertIn("TYPE_KIND_MISMATCH", checks(rep))

    def test_field_service_type_mismatch(self):
        rep = self.validate('syntax="proto3"; package p; message Q {} '
                            'service S { rpc C (Q) returns (Q); } message M { S a = 1; }')
        self.assertIn("TYPE_KIND_MISMATCH", checks(rep))

    def test_syntax_missing_warning(self):
        rep = self.validate('package p; message M { optional int32 a = 1; }')
        self.assertIn("SYNTAX_MISSING", checks(rep))

    def test_duplicate_type(self):
        rep = self.validate('syntax="proto3"; package p; message M {} message M {}')
        self.assertIn("DUPLICATE_TYPE", checks(rep))

    def test_duplicate_oneof_name(self):
        rep = self.validate(M("oneof o { int32 a = 1; } oneof o { int32 b = 2; }"))
        self.assertIn("DUPLICATE_FIELD_NAME", checks(rep))


class FieldCompareTests(unittest.TestCase):
    def test_identical_pass(self):
        verdict, rep = field_case("int32 a = 1;", "int32 a = 1;")
        self.assertEqual(verdict, "PASS")
        self.assertEqual(rep.findings, [])

    def test_field_added_info(self):
        verdict, rep = field_case("int32 a = 1;", "int32 a = 1; string b = 2;")
        self.assertEqual(verdict, "PASS")
        self.assertIn("FIELD_ADDED", checks(rep))

    def test_field_removed_unreserved_breaking(self):
        verdict, rep = field_case("int32 a = 1; string b = 2;", "int32 a = 1;")
        self.assertEqual(verdict, "FAIL")
        self.assertIn("FIELD_REMOVED_UNRESERVED", checks(rep))

    def test_field_removed_reserved_both_safe(self):
        verdict, rep = field_case("int32 a = 1; string b = 2;",
                                  'int32 a = 1; reserved 2; reserved "b";')
        self.assertEqual(verdict, "PASS")
        self.assertIn("FIELD_REMOVED_RESERVED", checks(rep))

    def test_field_removed_only_number_reserved(self):
        verdict, rep = field_case("string b = 2;", "reserved 2;")
        self.assertEqual(verdict, "FAIL")

    def test_field_removed_only_name_reserved(self):
        verdict, rep = field_case("string b = 2;", 'reserved "b";')
        self.assertEqual(verdict, "FAIL")

    def test_removal_policy_relaxed_warning(self):
        verdict, rep = run(M("string b = 2;"), M(""),
                           {"require_reserved_on_removal": False})
        self.assertEqual(sev_of(rep, "FIELD_REMOVED_UNRESERVED"), ["warning"])
        self.assertEqual(verdict, "PASS_WITH_WARNINGS")

    def test_required_field_added_proto2(self):
        verdict, rep = field_case("optional int32 a = 1;",
                                  "optional int32 a = 1; required string b = 2;",
                                  syntax="proto2")
        self.assertIn("REQUIRED_FIELD_ADDED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_field_renamed_breaking(self):
        verdict, rep = field_case("string user_name = 1;", "string account_name = 1;")
        self.assertIn("FIELD_RENAMED", checks(rep))
        self.assertEqual(sev_of(rep, "FIELD_RENAMED"), ["breaking"])
        self.assertEqual(verdict, "FAIL")

    def test_field_renamed_json_preserved_warning(self):
        verdict, rep = field_case('string user_name = 1 [json_name="userName"];',
                                  'string account_name = 1 [json_name="userName"];')
        self.assertEqual(sev_of(rep, "FIELD_RENAMED"), ["warning"])
        self.assertEqual(verdict, "PASS_WITH_WARNINGS")

    def test_rename_policy_warning(self):
        verdict, rep = run(M("string a = 1;"), M("string b = 1;"),
                           {"treat_rename_as": "warning"})
        self.assertEqual(sev_of(rep, "FIELD_RENAMED"), ["warning"])

    def test_field_number_changed(self):
        verdict, rep = field_case("string a = 1;", "string a = 2;")
        self.assertIn("FIELD_NUMBER_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_field_number_reused_different_type(self):
        verdict, rep = field_case("string a = 1;", "int32 b = 1;")
        self.assertIn("FIELD_NUMBER_REUSED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_reserved_number_reused(self):
        verdict, rep = field_case("int32 a = 1; reserved 5;",
                                  "int32 a = 1; string b = 5;")
        self.assertIn("RESERVED_NUMBER_REUSED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_reserved_name_reused(self):
        verdict, rep = field_case('int32 a = 1; reserved "b";',
                                  "int32 a = 1; string b = 5;")
        self.assertIn("RESERVED_NAME_REUSED", checks(rep))

    def test_reserved_range_removed(self):
        verdict, rep = field_case("int32 a = 1; reserved 5 to 8;", "int32 a = 1;")
        self.assertIn("RESERVED_RANGE_REMOVED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_reserved_range_shrunk(self):
        verdict, rep = field_case("reserved 5 to 8;", "reserved 5 to 6;")
        self.assertIn("RESERVED_RANGE_REMOVED", checks(rep))

    def test_reserved_range_split_cover_ok(self):
        verdict, rep = field_case("reserved 5 to 8;", "reserved 5 to 6, 7 to 8;")
        self.assertNotIn("RESERVED_RANGE_REMOVED", checks(rep))

    def test_reserved_name_removed(self):
        verdict, rep = field_case('reserved "b";', "")
        self.assertIn("RESERVED_NAME_REMOVED", checks(rep))

    def test_cardinality_repeated_to_singular(self):
        verdict, rep = field_case("repeated int32 a = 1;", "int32 a = 1;")
        self.assertIn("CARDINALITY_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_cardinality_singular_to_repeated(self):
        verdict, rep = field_case("int32 a = 1;", "repeated int32 a = 1;")
        self.assertIn("CARDINALITY_CHANGED", checks(rep))

    def test_packed_toggled(self):
        verdict, rep = field_case("repeated int32 a = 1 [packed=false];",
                                  "repeated int32 a = 1 [packed=true];")
        self.assertIn("PACKED_CHANGED", checks(rep))

    def test_label_became_required_proto2(self):
        verdict, rep = field_case("optional int32 a = 1;", "required int32 a = 1;",
                                  syntax="proto2")
        self.assertIn("LABEL_REQUIRED_ADDED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_label_required_removed_proto2(self):
        verdict, rep = field_case("required int32 a = 1;", "optional int32 a = 1;",
                                  syntax="proto2")
        self.assertIn("LABEL_REQUIRED_REMOVED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_presence_optional_added_proto3(self):
        verdict, rep = field_case("int32 a = 1;", "optional int32 a = 1;")
        self.assertIn("PRESENCE_CHANGED", checks(rep))

    def test_presence_optional_removed_proto3(self):
        verdict, rep = field_case("optional int32 a = 1;", "int32 a = 1;")
        self.assertIn("PRESENCE_CHANGED", checks(rep))

    def test_json_name_changed(self):
        verdict, rep = field_case('string a = 1 [json_name="x"];',
                                  'string a = 1 [json_name="y"];')
        self.assertIn("JSON_NAME_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_json_name_removed(self):
        verdict, rep = field_case('string my_field = 1 [json_name="custom"];',
                                  "string my_field = 1;")
        self.assertIn("JSON_NAME_CHANGED", checks(rep))

    def test_json_name_pinned_to_implicit_ok(self):
        verdict, rep = field_case("string my_field = 1;",
                                  'string my_field = 1 [json_name="myField"];')
        self.assertNotIn("JSON_NAME_CHANGED", checks(rep))

    def test_oneof_move_in(self):
        verdict, rep = run(M("string a = 1;"), M("oneof o { string a = 1; }"))
        self.assertIn("FIELD_ONEOF_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_oneof_move_out(self):
        verdict, rep = run(M("oneof o { string a = 1; }"), M("string a = 1;"))
        self.assertIn("FIELD_ONEOF_CHANGED", checks(rep))
        self.assertIn("ONEOF_REMOVED", checks(rep))

    def test_oneof_move_between(self):
        verdict, rep = run(M("oneof o { string a = 1; } oneof q { int32 b = 2; }"),
                           M("oneof o { int32 b = 2; } oneof q { string a = 1; }"))
        self.assertEqual(checks(rep) & {"FIELD_ONEOF_CHANGED"},
                         {"FIELD_ONEOF_CHANGED"})
        self.assertEqual(verdict, "FAIL")

    def test_default_changed_proto2(self):
        verdict, rep = field_case("optional int32 a = 1 [default=1];",
                                  "optional int32 a = 1 [default=2];",
                                  syntax="proto2")
        self.assertIn("DEFAULT_CHANGED", checks(rep))

    def test_deprecated_marking(self):
        verdict, rep = field_case("int32 a = 1;", "int32 a = 1 [deprecated=true];")
        self.assertIn("DEPRECATED_CHANGED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_reorder_fields_no_findings(self):
        verdict, rep = field_case("int32 a = 1; string b = 2;",
                                  "string b = 2; int32 a = 1;")
        self.assertEqual(rep.findings, [])
        self.assertEqual(verdict, "PASS")


# type-change matrix: (old, new, expected check or None, extra)
TYPE_CASES = [
    ("int32", "int64", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("int64", "int32", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("uint32", "int32", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("bool", "int32", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("int32", "bool", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("sint32", "sint64", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("sint32", "int32", "TYPE_CHANGED_WIRE_INCOMPATIBLE", ""),
    ("int32", "sint32", "TYPE_CHANGED_WIRE_INCOMPATIBLE", ""),
    ("fixed32", "float", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("float", "sfixed32", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("fixed64", "double", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("double", "sfixed64", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("string", "bytes", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("bytes", "string", "TYPE_CHANGED_WIRE_COMPATIBLE", ""),
    ("int32", "string", "TYPE_CHANGED_WIRE_INCOMPATIBLE", ""),
    ("string", "int32", "TYPE_CHANGED_WIRE_INCOMPATIBLE", ""),
    ("float", "double", "TYPE_CHANGED_WIRE_INCOMPATIBLE", ""),
    ("fixed32", "fixed64", "TYPE_CHANGED_WIRE_INCOMPATIBLE", ""),
    ("bool", "string", "TYPE_CHANGED_WIRE_INCOMPATIBLE", ""),
    ("int64", "fixed64", "TYPE_CHANGED_WIRE_INCOMPATIBLE", ""),
    ("E", "int32", "TYPE_CHANGED_WIRE_COMPATIBLE", "enum E { Z = 0; }"),
    ("int32", "E", "TYPE_CHANGED_WIRE_COMPATIBLE", "enum E { Z = 0; }"),
    ("E", "F", "ENUM_TYPE_CHANGED", "enum E { Z = 0; } enum F { Z = 0; }"),
    ("A", "B", "MESSAGE_TYPE_CHANGED", "message A {} message B {}"),
    ("A", "bytes", "TYPE_CHANGED_WIRE_COMPATIBLE", "message A {}"),
    ("bytes", "A", "TYPE_CHANGED_WIRE_COMPATIBLE", "message A {}"),
    ("A", "string", "MESSAGE_TYPE_CHANGED", "message A {}"),
    ("E", "string", "TYPE_CHANGED_WIRE_INCOMPATIBLE", "enum E { Z = 0; }"),
]


def _type_test(old_t, new_t, expected, extra):
    def t(self):
        verdict, rep = field_case(f"{old_t} a = 1;", f"{new_t} a = 1;",
                                  extra=extra)
        self.assertIn(expected, checks(rep))
        if expected.endswith("INCOMPATIBLE") or expected.endswith("_CHANGED") \
                and "WIRE_COMPATIBLE" not in expected:
            self.assertEqual(verdict, "FAIL")
    return t


for _i, (_o, _n, _e, _x) in enumerate(TYPE_CASES):
    setattr(FieldCompareTests, f"test_type_{_o}_to_{_n}_{_i}",
            _type_test(_o, _n, _e, _x))


class MapCompareTests(unittest.TestCase):
    def test_map_key_same_group_warning(self):
        verdict, rep = field_case("map<int32, string> m = 1;",
                                  "map<int64, string> m = 1;")
        self.assertEqual(sev_of(rep, "MAP_TYPE_CHANGED"), ["warning"])

    def test_map_key_cross_group_breaking(self):
        verdict, rep = field_case("map<int32, string> m = 1;",
                                  "map<string, string> m = 1;")
        self.assertEqual(sev_of(rep, "MAP_TYPE_CHANGED"), ["breaking"])
        self.assertEqual(verdict, "FAIL")

    def test_map_value_cross_wire(self):
        verdict, rep = field_case("map<string, int32> m = 1;",
                                  "map<string, string> m = 1;")
        self.assertIn("TYPE_CHANGED_WIRE_INCOMPATIBLE", checks(rep))

    def test_map_value_same_group(self):
        verdict, rep = field_case("map<string, int32> m = 1;",
                                  "map<string, int64> m = 1;")
        self.assertIn("TYPE_CHANGED_WIRE_COMPATIBLE", checks(rep))

    def test_map_to_repeated_entry_warning(self):
        verdict, rep = field_case("map<string, int32> m = 1;",
                                  "repeated Entry m = 1;",
                                  extra="message Entry { string key = 1; int32 value = 2; }")
        self.assertIn("MAP_ENTRY_CARDINALITY", checks(rep))

    def test_repeated_entry_to_map_warning(self):
        verdict, rep = field_case("repeated Entry m = 1;",
                                  "map<string, int32> m = 1;",
                                  extra="message Entry { string key = 1; int32 value = 2; }")
        self.assertIn("MAP_ENTRY_CARDINALITY", checks(rep))

    def test_map_to_singular_breaking(self):
        verdict, rep = field_case("map<string, int32> m = 1;", "string m = 1;")
        self.assertIn("MAP_TYPE_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")


class EnumCompareTests(unittest.TestCase):
    def enum_case(self, old_body, new_body):
        return run(f'syntax="proto3"; package p; enum E {{ {old_body} }}',
                   f'syntax="proto3"; package p; enum E {{ {new_body} }}')

    def test_value_added(self):
        verdict, rep = self.enum_case("Z=0; A=1;", "Z=0; A=1; B=2;")
        self.assertIn("ENUM_VALUE_ADDED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_value_removed_unreserved(self):
        verdict, rep = self.enum_case("Z=0; A=1;", "Z=0;")
        self.assertIn("ENUM_VALUE_REMOVED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_value_removed_reserved(self):
        verdict, rep = self.enum_case("Z=0; A=1;", 'Z=0; reserved 1; reserved "A";')
        self.assertIn("ENUM_VALUE_REMOVED_RESERVED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_value_renamed(self):
        verdict, rep = self.enum_case("Z=0; A=1;", "Z=0; B=1;")
        self.assertIn("ENUM_VALUE_RENAMED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_value_number_changed(self):
        verdict, rep = self.enum_case("Z=0; A=1;", "Z=0; A=2;")
        self.assertIn("ENUM_VALUE_NUMBER_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_reserved_range_removed(self):
        verdict, rep = self.enum_case("Z=0; reserved 5 to 8;", "Z=0;")
        self.assertIn("ENUM_RESERVED_REMOVED", checks(rep))

    def test_reserved_name_removed(self):
        verdict, rep = self.enum_case('Z=0; reserved "OLD";', "Z=0;")
        self.assertIn("ENUM_RESERVED_REMOVED", checks(rep))

    def test_reserved_reused(self):
        verdict, rep = self.enum_case("Z=0; reserved 5;", "Z=0; A=5;")
        self.assertIn("ENUM_RESERVED_REUSED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_allow_alias_removed(self):
        verdict, rep = self.enum_case("option allow_alias=true; Z=0; A=1;",
                                      "Z=0; A=1;")
        self.assertIn("ALLOW_ALIAS_REMOVED", checks(rep))


class TypeServiceCompareTests(unittest.TestCase):
    def test_message_removed(self):
        verdict, rep = run(M("int32 a = 1;", extra="message Gone { int32 x = 1; }"),
                           M("int32 a = 1;"))
        self.assertIn("MESSAGE_REMOVED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_message_added(self):
        verdict, rep = run(M("int32 a = 1;"),
                           M("int32 a = 1;", extra="message New { int32 x = 1; }"))
        self.assertIn("MESSAGE_ADDED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_enum_removed(self):
        verdict, rep = run(M("int32 a = 1;", extra="enum E { Z=0; }"), M("int32 a = 1;"))
        self.assertIn("ENUM_REMOVED", checks(rep))

    def test_service_removed(self):
        extra = "message Q {} service S { rpc C (Q) returns (Q); }"
        verdict, rep = run(M("int32 a = 1;", extra=extra),
                           M("int32 a = 1;", extra="message Q {}"))
        self.assertIn("SERVICE_REMOVED", checks(rep))

    def test_kind_change_message_to_enum(self):
        verdict, rep = run('syntax="proto3"; package p; message T { int32 a = 1; }',
                           'syntax="proto3"; package p; enum T { Z = 0; }')
        self.assertIn("TYPE_KIND_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_kind_change_enum_to_message(self):
        verdict, rep = run('syntax="proto3"; package p; enum T { Z = 0; }',
                           'syntax="proto3"; package p; message T { int32 a = 1; }')
        self.assertIn("TYPE_KIND_CHANGED", checks(rep))

    def test_message_rename_candidate(self):
        verdict, rep = run('syntax="proto3"; package p; message Old { int32 a = 1; }',
                           'syntax="proto3"; package p; message New { int32 a = 1; }')
        self.assertIn("TYPE_RENAME_CANDIDATE", checks(rep))
        self.assertIn("MESSAGE_REMOVED", checks(rep))

    def test_package_changed(self):
        verdict, rep = run(M("int32 a = 1;", package="p.v1"),
                           M("int32 a = 1;", package="p.v2"))
        self.assertIn("PACKAGE_CHANGED", checks(rep))
        self.assertNotIn("MESSAGE_REMOVED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_package_removed(self):
        verdict, rep = run(M("int32 a = 1;"),
                           'syntax="proto3"; message M { int32 a = 1; }')
        self.assertIn("PACKAGE_CHANGED", checks(rep))

    def test_syntax_proto2_to_proto3(self):
        verdict, rep = run(M("optional int32 a = 1;", syntax="proto2"),
                           M("int32 a = 1;", syntax="proto3"))
        self.assertIn("SYNTAX_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_syntax_proto3_to_proto2(self):
        verdict, rep = run(M("int32 a = 1;", syntax="proto3"),
                           M("optional int32 a = 1;", syntax="proto2"))
        self.assertIn("SYNTAX_CHANGED", checks(rep))

    def svc(self, old_rpc, new_rpc):
        base = 'syntax="proto3"; package p; message Q {} message R {} service S { %s }'
        return run(base % old_rpc, base % new_rpc)

    def test_rpc_removed(self):
        verdict, rep = self.svc("rpc C (Q) returns (R);", "")
        self.assertIn("RPC_REMOVED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_rpc_added(self):
        verdict, rep = self.svc("", "rpc C (Q) returns (R);")
        self.assertIn("RPC_ADDED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_rpc_rename_candidate(self):
        verdict, rep = self.svc("rpc Old (Q) returns (R);",
                                "rpc New (Q) returns (R);")
        self.assertIn("RPC_RENAME_CANDIDATE", checks(rep))
        self.assertIn("RPC_REMOVED", checks(rep))

    def test_rpc_request_type_changed(self):
        verdict, rep = self.svc("rpc C (Q) returns (R);",
                                "rpc C (R) returns (R);")
        self.assertIn("RPC_TYPE_CHANGED", checks(rep))

    def test_rpc_response_type_changed(self):
        verdict, rep = self.svc("rpc C (Q) returns (R);",
                                "rpc C (Q) returns (Q);")
        self.assertIn("RPC_TYPE_CHANGED", checks(rep))

    def test_rpc_streaming_request_changed(self):
        verdict, rep = self.svc("rpc C (Q) returns (R);",
                                "rpc C (stream Q) returns (R);")
        self.assertIn("RPC_STREAMING_CHANGED", checks(rep))

    def test_rpc_streaming_response_changed(self):
        verdict, rep = self.svc("rpc C (Q) returns (stream R);",
                                "rpc C (Q) returns (R);")
        self.assertIn("RPC_STREAMING_CHANGED", checks(rep))

    def test_import_removed(self):
        old = 'syntax="proto3"; package p; import "a.proto"; message M {}'
        new = 'syntax="proto3"; package p; message M {}'
        verdict, rep = run(old, new)
        self.assertIn("IMPORT_REMOVED", checks(rep))

    def test_imports_not_resolved_info(self):
        old = 'syntax="proto3"; package p; import "a.proto"; message M {}'
        verdict, rep = run(old, old)
        self.assertIn("IMPORTS_NOT_RESOLVED", checks(rep))
        self.assertEqual(verdict, "PASS")


class PolicyWaiverTests(unittest.TestCase):
    def test_disable_hard_floor_weakening(self):
        verdict, rep = run(M("int32 a = 1;"), M("string a = 1;"),
                           {"disabled_checks": ["TYPE_CHANGED_WIRE_INCOMPATIBLE"]})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertIn("TYPE_CHANGED_WIRE_INCOMPATIBLE", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_disable_breaking_weakening(self):
        verdict, rep = run(M("int32 a = 1; string b = 2;"), M("int32 a = 1;"),
                           {"disabled_checks": ["FIELD_REMOVED_UNRESERVED"]})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_disable_warning_allowed(self):
        verdict, rep = run(M("int32 a = 1;"), M("int64 a = 1;"),
                           {"disabled_checks": ["TYPE_CHANGED_WIRE_COMPATIBLE"]})
        self.assertNotIn("TYPE_CHANGED_WIRE_COMPATIBLE", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_downgrade_override_weakening(self):
        verdict, rep = run(M("int32 a = 1; string b = 2;"), M("int32 a = 1;"),
                           {"severity_overrides": {"FIELD_REMOVED_UNRESERVED": "warning"}})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_escalate_override_applied(self):
        verdict, rep = run(M("int32 a = 1;"), M("int64 a = 1;"),
                           {"severity_overrides": {"TYPE_CHANGED_WIRE_COMPATIBLE": "breaking"}})
        self.assertEqual(sev_of(rep, "TYPE_CHANGED_WIRE_COMPATIBLE"), ["breaking"])
        self.assertEqual(verdict, "FAIL")

    def test_max_waiver_days_over_cap(self):
        verdict, rep = run(M("int32 a = 1;"), M("int32 a = 1;"),
                           {"max_waiver_days": 365})
        self.assertIn("POLICY_WEAKENING", checks(rep))

    def test_treat_rename_info_weakening(self):
        verdict, rep = run(M("string a = 1;"), M("string b = 1;"),
                           {"treat_rename_as": "info"})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertEqual(sev_of(rep, "FIELD_RENAMED"), ["warning"])

    def test_fail_on_warning(self):
        verdict, rep = run(M("int32 a = 1;"), M("int64 a = 1;"),
                           {"fail_on": "warning"})
        self.assertEqual(verdict, "FAIL")

    def test_policy_null_rejected(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"fail_on": None})

    def test_policy_wrong_type_rejected(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"require_reserved_on_removal": "yes"})

    def test_policy_bool_is_not_int(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"max_waiver_days": True})

    def test_policy_unknown_key_rejected(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"surprise": 1})

    def test_policy_unknown_check_rejected(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"disabled_checks": ["NOPE"]})

    def test_policy_duplicate_json_key_rejected(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write('{"fail_on": "breaking", "fail_on": "warning"}')
            path = fh.name
        try:
            with self.assertRaises(g.InputError):
                g.load_policy(path)
        finally:
            os.unlink(path)

    def waiver(self, **kw):
        w = {"check": "FIELD_REMOVED_UNRESERVED", "subject": "p.M.b",
             "reason": "clients migrated in v2 rollout",
             "approver": "alice", "requester": "bob",
             "expires": "2026-03-01"}
        w.update(kw)
        return {"waivers": [w]}

    def removal(self, pol):
        return run(M("int32 a = 1; string b = 2;"), M("int32 a = 1;"), pol)

    def test_valid_waiver_pass_with_waivers(self):
        verdict, rep = self.removal(self.waiver())
        self.assertEqual(verdict, "PASS_WITH_WAIVERS")
        self.assertTrue(any(f["waived"] for f in rep.findings))

    def test_expired_waiver_invalid(self):
        verdict, rep = self.removal(self.waiver(expires="2025-12-31"))
        self.assertIn("WAIVER_INVALID", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_self_approved_waiver_separator_variants(self):
        verdict, rep = self.removal(self.waiver(approver="Alice.Smith",
                                                requester="alice_smith"))
        self.assertIn("WAIVER_INVALID", checks(rep))

    def test_self_approved_waiver_case_and_space(self):
        verdict, rep = self.removal(self.waiver(approver=" ALICE ",
                                                requester="alice"))
        self.assertIn("WAIVER_INVALID", checks(rep))

    def test_hard_floor_waiver_invalid(self):
        pol = {"waivers": [{"check": "TYPE_CHANGED_WIRE_INCOMPATIBLE",
                            "subject": "p.M.a",
                            "reason": "we accept the breakage fully",
                            "approver": "alice", "requester": "bob",
                            "expires": "2026-03-01"}]}
        verdict, rep = run(M("int32 a = 1;"), M("string a = 1;"), pol)
        self.assertIn("WAIVER_INVALID", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_waiver_subject_case_variant_no_match(self):
        verdict, rep = self.removal(self.waiver(subject="P.M.B"))
        self.assertIn("WAIVER_UNUSED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_waiver_subject_whitespace_invalid(self):
        verdict, rep = self.removal(self.waiver(subject=" p.M.b "))
        self.assertIn("WAIVER_INVALID", checks(rep))

    def test_waiver_subject_unicode_invalid(self):
        verdict, rep = self.removal(self.waiver(subject="p.M.b\u200b"))
        self.assertIn("WAIVER_INVALID", checks(rep))

    def test_waiver_short_reason_invalid(self):
        verdict, rep = self.removal(self.waiver(reason="ok"))
        self.assertIn("WAIVER_INVALID", checks(rep))

    def test_waiver_over_cap_invalid(self):
        verdict, rep = self.removal(self.waiver(expires="2027-06-01"))
        self.assertIn("WAIVER_INVALID", checks(rep))

    def test_waiver_unused(self):
        verdict, rep = run(M("int32 a = 1;"), M("int32 a = 1;"), self.waiver())
        self.assertIn("WAIVER_UNUSED", checks(rep))

    def test_waiver_exact_scope_only(self):
        verdict, rep = run(M("string b = 2; string c = 3;"), M(""),
                           self.waiver())
        self.assertEqual(verdict, "FAIL")
        waived = [f for f in rep.findings if f["waived"]]
        self.assertEqual(len(waived), 1)


class FingerprintTests(unittest.TestCase):
    def fp(self, text):
        return g.fingerprint(g.parse_schema(text))

    def test_reorder_and_comments_same(self):
        a = M("int32 a = 1; string b = 2;", extra="message N { int32 x = 1; }")
        b = ('// comment\nsyntax="proto3"; package p; '
             'message N { int32 x = 1; } message M { string b = 2; /* c */ int32 a = 1; }')
        self.assertEqual(self.fp(a), self.fp(b))

    def test_json_name_changes_fingerprint(self):
        self.assertNotEqual(self.fp(M("string a = 1;")),
                            self.fp(M('string a = 1 [json_name="x"];')))

    def test_label_changes_fingerprint(self):
        self.assertNotEqual(self.fp(M("int32 a = 1;")),
                            self.fp(M("repeated int32 a = 1;")))

    def test_reserved_changes_fingerprint(self):
        self.assertNotEqual(self.fp(M("int32 a = 1;")),
                            self.fp(M("int32 a = 1; reserved 5;")))

    def test_oneof_changes_fingerprint(self):
        self.assertNotEqual(self.fp(M("int32 a = 1;")),
                            self.fp(M("oneof o { int32 a = 1; }")))

    def test_enum_number_changes_fingerprint(self):
        a = 'syntax="proto3"; package p; enum E { Z=0; A=1; }'
        b = 'syntax="proto3"; package p; enum E { Z=0; A=2; }'
        self.assertNotEqual(self.fp(a), self.fp(b))

    def test_rpc_streaming_changes_fingerprint(self):
        a = 'syntax="proto3"; package p; message Q {} service S { rpc C (Q) returns (Q); }'
        b = 'syntax="proto3"; package p; message Q {} service S { rpc C (stream Q) returns (Q); }'
        self.assertNotEqual(self.fp(a), self.fp(b))

    def test_package_changes_fingerprint(self):
        self.assertNotEqual(self.fp(M("int32 a = 1;", package="p")),
                            self.fp(M("int32 a = 1;", package="q")))

    def test_syntax_changes_fingerprint(self):
        self.assertNotEqual(self.fp(M("optional int32 a = 1;", syntax="proto2")),
                            self.fp(M("optional int32 a = 1;", syntax="proto3")))

    def test_default_changes_fingerprint(self):
        self.assertNotEqual(
            self.fp(M("optional int32 a = 1 [default=1];", syntax="proto2")),
            self.fp(M("optional int32 a = 1 [default=2];", syntax="proto2")))

    def test_packed_changes_fingerprint(self):
        self.assertNotEqual(self.fp(M("repeated int32 a = 1 [packed=true];")),
                            self.fp(M("repeated int32 a = 1 [packed=false];")))


class MaskedTests(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args],
                              capture_output=True, text=True)

    def write(self, text, suffix=".proto"):
        fh = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False)
        fh.write(text); fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_masked_no_identifier_leak(self):
        old = self.write(M("string secret_field = 1; int32 other_field = 2;",
                           package="acme.secretpkg",
                           extra="enum HiddenStatus { HIDDEN_UNSPEC = 0; }"))
        new = self.write(M("string secret_field = 1;",
                           package="acme.secretpkg",
                           extra="enum HiddenStatus { HIDDEN_UNSPEC = 0; }"))
        # rename message M -> keep; use distinctive names via package/fields
        r = self.cli("check", old, new, "--masked", "--format", "json")
        for ident in ("secret_field", "other_field", "secretpkg", "acme",
                      "HiddenStatus", "HIDDEN_UNSPEC", "secretField",
                      "otherField", os.path.basename(old)):
            self.assertNotIn(ident, r.stdout)
        data = json.loads(r.stdout)
        self.assertTrue(data["masked"])
        self.assertEqual(data["verdict"], "FAIL")

    def test_masked_fingerprint_salted(self):
        path = self.write(M("int32 alpha_field = 1;"))
        plain = self.cli("fingerprint", path).stdout.strip()
        masked = self.cli("fingerprint", path, "--masked").stdout.strip()
        self.assertNotEqual(plain, masked)
        self.assertEqual(len(masked), 64)

    def test_masked_error_no_leak(self):
        path = self.write('syntax="proto3"; package secretpkg; message Hidden { int32 a = ; }')
        r = self.cli("check", path, path, "--masked")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("secretpkg", r.stderr)
        self.assertNotIn("Hidden", r.stderr)


class CliTests(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args],
                              capture_output=True, text=True)

    def write(self, text, suffix=".proto"):
        fh = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False)
        fh.write(text); fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_check_pass_exit0(self):
        a = self.write(M("int32 a = 1;")); b = self.write(M("int32 a = 1; string c = 2;"))
        r = self.cli("check", a, b)
        self.assertEqual(r.returncode, 0)
        self.assertIn("verdict: PASS", r.stdout)

    def test_check_fail_exit1(self):
        a = self.write(M("int32 a = 1;")); b = self.write(M("string a = 1;"))
        self.assertEqual(self.cli("check", a, b).returncode, 1)

    def test_check_input_error_exit2(self):
        a = self.write("not a proto !!!")
        r = self.cli("check", a, a)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_missing_file_exit2(self):
        self.assertEqual(self.cli("check", "/nonexistent/x.proto",
                                  "/nonexistent/y.proto").returncode, 2)

    def test_no_args_exit2(self):
        self.assertEqual(self.cli().returncode, 2)

    def test_bad_flag_exit2(self):
        self.assertEqual(self.cli("check", "--nope").returncode, 2)

    def test_validate_pass_and_fail(self):
        ok = self.write(M("int32 a = 1;"))
        bad = self.write(M("int32 a = 1; string b = 1;"))
        self.assertEqual(self.cli("validate", ok).returncode, 0)
        self.assertEqual(self.cli("validate", bad).returncode, 1)

    def test_fingerprint_cli(self):
        a = self.write(M("int32 a = 1;"))
        r = self.cli("fingerprint", a)
        self.assertEqual(r.returncode, 0)
        self.assertRegex(r.stdout.strip(), r"^[0-9a-f]{64}$")

    def test_explain_known(self):
        r = self.cli("explain", "FIELD_NUMBER_REUSED")
        self.assertEqual(r.returncode, 0)
        self.assertIn("hard_floor=True", r.stdout)

    def test_explain_unknown_exit2(self):
        self.assertEqual(self.cli("explain", "NOPE").returncode, 2)

    def test_json_format_and_denominators(self):
        a = self.write(M("int32 a = 1;")); b = self.write(M("int32 a = 1; string c = 2;"))
        r = self.cli("check", a, b, "--format", "json")
        data = json.loads(r.stdout)
        self.assertEqual(data["counts"]["old"]["fields"], 1)
        self.assertEqual(data["counts"]["new"]["fields"], 2)
        self.assertGreater(data["summary"]["check_evaluations"], 0)
        self.assertNotIn("checks_run", data["summary"])
        self.assertIn("remediation_plan", data)

    def test_invalid_utf8_exit2(self):
        fh = tempfile.NamedTemporaryFile("wb", suffix=".proto", delete=False)
        fh.write(b'syntax="proto3"; \xff\xfe'); fh.close()
        self.addCleanup(os.unlink, fh.name)
        r = self.cli("validate", fh.name)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_oversized_file_exit2(self):
        fh = tempfile.NamedTemporaryFile("w", suffix=".proto", delete=False)
        fh.write("//" + "x" * (g.MAX_FILE_BYTES + 10)); fh.close()
        self.addCleanup(os.unlink, fh.name)
        self.assertEqual(self.cli("validate", fh.name).returncode, 2)

    def test_as_of_invalid_exit2(self):
        a = self.write(M("int32 a = 1;"))
        self.assertEqual(self.cli("check", a, a, "--as-of", "2026-13-40").returncode, 2)

    def test_examples_healthy_pass_breaking_fail(self):
        healthy = self.cli("check",
                           os.path.join(ROOT, "examples", "old-healthy.proto"),
                           os.path.join(ROOT, "examples", "new-healthy.proto"),
                           "--policy",
                           os.path.join(ROOT, "templates", "policy-template.json"))
        self.assertEqual(healthy.returncode, 0, healthy.stdout + healthy.stderr)
        breaking = self.cli("check",
                            os.path.join(ROOT, "examples", "old-breaking.proto"),
                            os.path.join(ROOT, "examples", "new-breaking.proto"))
        self.assertEqual(breaking.returncode, 1)


if __name__ == "__main__":
    unittest.main()


class ExtraProbeTests(unittest.TestCase):
    def test_enum_alias_removed_is_removal_not_rename(self):
        old = ('syntax="proto3"; package p; enum E { option allow_alias=true; '
               'Z=0; A=1; B=1; }')
        new = ('syntax="proto3"; package p; enum E { option allow_alias=true; '
               'Z=0; A=1; }')
        verdict, rep = run(old, new)
        self.assertIn("ENUM_VALUE_REMOVED", checks(rep))
        self.assertNotIn("ENUM_VALUE_RENAMED", checks(rep))

    def test_rename_plus_type_change_is_number_reuse(self):
        verdict, rep = field_case("int32 a = 1;", "int64 b = 1;")
        self.assertIn("FIELD_NUMBER_REUSED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_unresolved_type_name_change_breaking(self):
        verdict, rep = field_case("Imported a = 1;", "Other a = 1;")
        self.assertIn("MESSAGE_TYPE_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_service_rename_candidate(self):
        old = ('syntax="proto3"; package p; message Q {} '
               'service Old { rpc C (Q) returns (Q); }')
        new = ('syntax="proto3"; package p; message Q {} '
               'service New { rpc C (Q) returns (Q); }')
        verdict, rep = run(old, new)
        self.assertIn("TYPE_RENAME_CANDIDATE", checks(rep))

    def test_waiver_confusable_approver(self):
        pol = {"waivers": [{"check": "FIELD_REMOVED_UNRESERVED",
                            "subject": "p.M.b",
                            "reason": "clients migrated in v2 rollout",
                            "approver": "\u0430lice", "requester": "alice",
                            "expires": "2026-03-01"}]}
        verdict, rep = run(M("int32 a = 1; string b = 2;"), M("int32 a = 1;"), pol)
        self.assertIn("WAIVER_INVALID", checks(rep))

    def test_masked_structural_values_preserved(self):
        masker = g.Masker({"warning", "breaking", "secret_field"})
        out = masker.mask_obj({"severity": "warning", "verdict": "FAIL",
                               "subject": "p.M.secret_field",
                               "message": "field secret_field removed"})
        self.assertEqual(out["severity"], "warning")
        self.assertNotIn("secret_field", out["subject"] + out["message"])


# ------------------------------------------------------- improvement round 1
import time as _time


def _waiver(check, subject, **kw):
    w = {"check": check, "subject": subject,
         "reason": "clients migrated in v2 rollout",
         "approver": "alice", "requester": "bob", "expires": "2026-03-01"}
    w.update(kw)
    return {"waivers": [w]}


class MaskedLeakRound1Tests(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args],
                              capture_output=True, text=True)

    def write(self, text, suffix=".proto"):
        fh = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False)
        fh.write(text); fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_masked_unresolved_and_referenced_types_no_leak(self):
        old = self.write(
            'syntax="proto3"; package acme.secretpkg; '
            'option java_package = "com.hiddenpkg.proto"; '
            'import public "hidden/secret_types.proto"; '
            'message Vault { SecretImported alpha = 1; '
            'map<string, HiddenValue> beta = 2; OldSecret gamma = 3; } '
            'service HiddenSvc { rpc Fetch (SecretRequest) returns (SecretResponse); }')
        new = self.write(
            'syntax="proto3"; package acme.secretpkg; '
            'option java_package = "com.otherhidden.proto"; '
            'import weak "hidden/secret_types.proto"; '
            'message Vault { SecretImported alpha = 1; '
            'map<string, HiddenValue> beta = 2; NewSecret gamma = 3; } '
            'service HiddenSvc { rpc Fetch (SecretRequest) returns (SecretResponse); }')
        r = self.cli("check", old, new, "--masked", "--format", "json")
        blob = r.stdout + r.stderr
        for ident in ("SecretImported", "HiddenValue", "OldSecret",
                      "NewSecret", "SecretRequest", "SecretResponse",
                      "HiddenSvc", "Vault", "alpha", "beta", "gamma",
                      "secretpkg", "acme", "hiddenpkg", "otherhidden",
                      "secret_types", "Fetch"):
            self.assertNotIn(ident, blob, ident)
        data = json.loads(r.stdout)
        self.assertEqual(data["verdict"], "FAIL")  # message type changed

    def test_masked_validate_unresolved_no_leak(self):
        path = self.write(M("MissingSecretType alpha_field = 1;",
                            package="acme.secretpkg"))
        r = self.cli("validate", path, "--masked", "--format", "json")
        self.assertNotIn("MissingSecretType", r.stdout + r.stderr)
        self.assertNotIn("alpha_field", r.stdout + r.stderr)
        self.assertNotIn("secretpkg", r.stdout + r.stderr)

    def test_masked_argparse_does_not_echo_values(self):
        a = self.write(M("int32 a = 1;"))
        r = self.cli("check", a, a, "--masked", "--format", "SECRETCHOICE")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("SECRETCHOICE", r.stdout + r.stderr)
        r = self.cli("check", a, a, "--masked", "--secretflag")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("secretflag", r.stdout + r.stderr)

    def test_masked_subject_suffix_span(self):
        masker = g.Masker({"legacy_code", "secret_field", "p", "M"})
        out = masker.mask("p.M.reserved_name_legacy_code p.M.secret_field_2.new")
        self.assertNotIn("legacy_code", out)
        self.assertNotIn("secret_field", out)
        self.assertIn("reserved_name_", out)

    def test_masked_single_pass_perf(self):
        idents = {f"identifier_{i}" for i in range(5000)}
        masker = g.Masker(idents)
        text = " ".join(f"field identifier_{i % 5000} removed from pkg.Msg{i % 97}"
                        for i in range(20000))
        start = _time.monotonic()
        out = masker.mask(text)
        elapsed = _time.monotonic() - start
        self.assertNotIn("identifier_42", out)
        self.assertLess(elapsed, 5.0)


class DisabledChecksRound1Tests(unittest.TestCase):
    def test_disable_unresolved_when_breaking_policy(self):
        verdict, rep = run(M("Missing a = 1;"), M("Missing a = 1;"),
                           {"unresolved_types": "breaking",
                            "disabled_checks": ["UNRESOLVED_TYPE"]})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertIn("UNRESOLVED_TYPE", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_disable_unresolved_when_warning_policy_allowed(self):
        verdict, rep = run(M("Missing a = 1;"), M("Missing a = 1;"),
                           {"disabled_checks": ["UNRESOLVED_TYPE"]})
        self.assertNotIn("UNRESOLVED_TYPE", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_disable_escalated_by_override(self):
        verdict, rep = run(M("int32 a = 1;"), M("int64 a = 1;"),
                           {"severity_overrides":
                            {"TYPE_CHANGED_WIRE_COMPATIBLE": "breaking"},
                            "disabled_checks": ["TYPE_CHANGED_WIRE_COMPATIBLE"]})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertEqual(sev_of(rep, "TYPE_CHANGED_WIRE_COMPATIBLE"),
                         ["breaking"])
        self.assertEqual(verdict, "FAIL")

    def test_downgrade_override_against_breaking_knob(self):
        verdict, rep = run(M("Missing a = 1;"), M("Missing a = 1;"),
                           {"unresolved_types": "breaking",
                            "severity_overrides": {"UNRESOLVED_TYPE": "warning"}})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertIn("breaking", sev_of(rep, "UNRESOLVED_TYPE"))
        self.assertEqual(verdict, "FAIL")

    def test_disable_rename_when_treat_warning_allowed(self):
        verdict, rep = run(M("string a = 1;"), M("string b = 1;"),
                           {"treat_rename_as": "warning",
                            "disabled_checks": ["FIELD_RENAMED"]})
        self.assertNotIn("FIELD_RENAMED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_disable_rename_when_treat_breaking_weakening(self):
        verdict, rep = run(M("string a = 1;"), M("string b = 1;"),
                           {"treat_rename_as": "breaking",
                            "disabled_checks": ["FIELD_RENAMED"]})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_disable_removal_when_not_required_allowed(self):
        verdict, rep = run(M("string b = 2;"), M(""),
                           {"require_reserved_on_removal": False,
                            "disabled_checks": ["FIELD_REMOVED_UNRESERVED"]})
        self.assertNotIn("FIELD_REMOVED_UNRESERVED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_disable_removal_when_required_weakening(self):
        verdict, rep = run(M("string b = 2;"), M(""),
                           {"require_reserved_on_removal": True,
                            "disabled_checks": ["FIELD_REMOVED_UNRESERVED"]})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_override_escalate_rename_then_disable(self):
        verdict, rep = run(M("string a = 1;"), M("string b = 1;"),
                           {"treat_rename_as": "warning",
                            "severity_overrides": {"FIELD_RENAMED": "breaking"},
                            "disabled_checks": ["FIELD_RENAMED"]})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertEqual(verdict, "FAIL")


class MapEntryRound1Tests(unittest.TestCase):
    def assert_entry(self, entry_body, map_type="map<string, int32>",
                     entry_name="Entry"):
        extra = f"message {entry_name} {{ {entry_body} }}"
        for old_f, new_f in ((f"{map_type} m = 1;", f"repeated {entry_name} m = 1;"),
                             (f"repeated {entry_name} m = 1;", f"{map_type} m = 1;")):
            verdict, rep = field_case(old_f, new_f, extra=extra)
            self.assertIn("MAP_ENTRY_CARDINALITY", checks(rep), (old_f, new_f))
            self.assertNotEqual(verdict, "FAIL")

    def assert_not_entry(self, entry_body, map_type="map<string, int32>",
                         entry_name="Entry"):
        extra = f"message {entry_name} {{ {entry_body} }}"
        for old_f, new_f in ((f"{map_type} m = 1;", f"repeated {entry_name} m = 1;"),
                             (f"repeated {entry_name} m = 1;", f"{map_type} m = 1;")):
            verdict, rep = field_case(old_f, new_f, extra=extra)
            self.assertIn("MAP_TYPE_CHANGED", checks(rep), (old_f, new_f))
            self.assertEqual(sev_of(rep, "MAP_TYPE_CHANGED"), ["breaking"])
            self.assertEqual(verdict, "FAIL")

    def test_exact_entry_both_directions(self):
        self.assert_entry("string key = 1; int32 value = 2;")

    def test_entry_message_value(self):
        extra = ("message Entry { string key = 1; Inner value = 2; } "
                 "message Inner { int32 x = 1; }")
        verdict, rep = field_case("map<string, Inner> m = 1;",
                                  "repeated Entry m = 1;", extra=extra)
        self.assertIn("MAP_ENTRY_CARDINALITY", checks(rep))

    def test_wrong_key_type_not_entry(self):
        self.assert_not_entry("int64 key = 1; int32 value = 2;")

    def test_wrong_value_type_not_entry(self):
        self.assert_not_entry("string key = 1; int64 value = 2;")

    def test_extra_field_not_entry(self):
        self.assert_not_entry("string key = 1; int32 value = 2; string extra = 3;")

    def test_swapped_numbers_not_entry(self):
        self.assert_not_entry("int32 value = 1; string key = 2;")

    def test_wrong_names_not_entry(self):
        self.assert_not_entry("string k = 1; int32 v = 2;")

    def test_repeated_value_not_entry(self):
        self.assert_not_entry("string key = 1; repeated int32 value = 2;")

    def test_unresolved_entry_not_entry(self):
        verdict, rep = field_case("map<string, int32> m = 1;",
                                  "repeated MissingEntry m = 1;")
        self.assertIn("MAP_TYPE_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_singular_entry_not_entry(self):
        verdict, rep = field_case(
            "map<string, int32> m = 1;", "Entry m = 1;",
            extra="message Entry { string key = 1; int32 value = 2; }")
        self.assertIn("MAP_TYPE_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")


class FileOptionRound1Tests(unittest.TestCase):
    def opt_case(self, old_opt, new_opt):
        base = 'syntax="proto3"; package p; %s message M { int32 a = 1; }'
        return run(base % old_opt, base % new_opt)

    def test_namespace_options_breaking_and_fingerprint(self):
        for name in ("java_package", "go_package", "csharp_namespace",
                     "php_namespace", "ruby_package", "swift_prefix",
                     "objc_class_prefix", "java_outer_classname"):
            old = f'option {name} = "com.acme.v1";'
            new = f'option {name} = "com.acme.v2";'
            verdict, rep = self.opt_case(old, new)
            self.assertEqual(sev_of(rep, "FILE_OPTION_CHANGED"),
                             ["breaking"], name)
            self.assertEqual(verdict, "FAIL", name)
            a = g.parse_schema(f'syntax="proto3"; package p; {old} message M {{}}')
            b = g.parse_schema(f'syntax="proto3"; package p; {new} message M {{}}')
            self.assertNotEqual(g.fingerprint(a), g.fingerprint(b), name)

    def test_tuning_options_warning(self):
        for old, new in (("option java_multiple_files = true;",
                          "option java_multiple_files = false;"),
                         ("option cc_enable_arenas = true;",
                          "option cc_enable_arenas = false;"),
                         ("option optimize_for = SPEED;",
                          "option optimize_for = CODE_SIZE;")):
            verdict, rep = self.opt_case(old, new)
            self.assertEqual(sev_of(rep, "FILE_OPTION_CHANGED"),
                             ["warning"], old)
            self.assertEqual(verdict, "PASS_WITH_WARNINGS", old)

    def test_file_option_added_and_removed(self):
        verdict, rep = self.opt_case("", 'option go_package = "example.com/p";')
        self.assertIn("FILE_OPTION_CHANGED", checks(rep))
        verdict, rep = self.opt_case('option go_package = "example.com/p";', "")
        self.assertIn("FILE_OPTION_CHANGED", checks(rep))

    def test_same_file_option_no_finding(self):
        verdict, rep = self.opt_case('option go_package = "example.com/p";',
                                     'option go_package = "example.com/p";')
        self.assertNotIn("FILE_OPTION_CHANGED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_import_modifier_changed(self):
        old = 'syntax="proto3"; package p; import public "a.proto"; message M {}'
        new = 'syntax="proto3"; package p; import weak "a.proto"; message M {}'
        verdict, rep = run(old, new)
        self.assertIn("IMPORT_MODIFIER_CHANGED", checks(rep))
        self.assertNotEqual(g.fingerprint(g.parse_schema(old)),
                            g.fingerprint(g.parse_schema(new)))
        new2 = 'syntax="proto3"; package p; import "a.proto"; message M {}'
        verdict, rep = run(old, new2)
        self.assertIn("IMPORT_MODIFIER_CHANGED", checks(rep))

    def test_rpc_deprecated_changed(self):
        base = ('syntax="proto3"; package p; message Q {} '
                'service S { rpc C (Q) returns (Q) %s }')
        verdict, rep = run(base % ";", base % "{ option deprecated = true; }")
        self.assertIn("DEPRECATED_CHANGED", checks(rep))
        self.assertNotEqual(
            g.fingerprint(g.parse_schema(base % ";")),
            g.fingerprint(g.parse_schema(base % "{ option deprecated = true; }")))

    def test_enum_value_deprecated_changed(self):
        old = 'syntax="proto3"; package p; enum E { Z = 0; A = 1; }'
        new = 'syntax="proto3"; package p; enum E { Z = 0; A = 1 [deprecated = true]; }'
        verdict, rep = run(old, new)
        self.assertIn("DEPRECATED_CHANGED", checks(rep))

    def test_message_enum_service_deprecated_changed(self):
        old = ('syntax="proto3"; package p; message Q {} enum E { Z = 0; } '
               'service S { rpc C (Q) returns (Q); }')
        new = ('syntax="proto3"; package p; message Q { option deprecated = true; } '
               'enum E { option deprecated = true; Z = 0; } '
               'service S { option deprecated = true; rpc C (Q) returns (Q); }')
        verdict, rep = run(old, new)
        self.assertEqual(
            len([f for f in rep.findings if f["check"] == "DEPRECATED_CHANGED"]), 3)


class WaiverRound1Tests(unittest.TestCase):
    def test_one_waiver_one_reserved_name(self):
        old = M('int32 a = 1; reserved "alpha", "beta";')
        verdict, rep = run(old, M("int32 a = 1;"),
                           _waiver("RESERVED_NAME_REMOVED",
                                   "p.M.reserved_name_alpha"))
        self.assertEqual(verdict, "FAIL")  # beta still breaking
        waived = [f for f in rep.findings if f["waived"]]
        self.assertEqual(len(waived), 1)
        self.assertEqual(waived[0]["subject"], "p.M.reserved_name_alpha")

    def test_one_waiver_one_reserved_range(self):
        old = M("int32 a = 1; reserved 5 to 6, 10 to 12;")
        verdict, rep = run(old, M("int32 a = 1;"),
                           _waiver("RESERVED_RANGE_REMOVED",
                                   "p.M.reserved_5_to_6"))
        # hard floor: cannot be waived at all
        self.assertIn("WAIVER_INVALID", checks(rep))
        self.assertEqual(verdict, "FAIL")
        subjects = {f["subject"] for f in rep.findings
                    if f["check"] == "RESERVED_RANGE_REMOVED"}
        self.assertEqual(subjects, {"p.M.reserved_5_to_6",
                                    "p.M.reserved_10_to_12"})

    def test_validation_side_in_subject(self):
        both = M("int32 a = 1; string a = 2;")
        verdict, rep = run(both, both,
                           _waiver("DUPLICATE_FIELD_NAME", "p.M.a_2.new"))
        waived = [f for f in rep.findings if f["waived"]]
        self.assertEqual(len(waived), 1)
        self.assertEqual(waived[0]["schema"], "new")
        self.assertEqual(verdict, "FAIL")  # old side remains

    def test_diacritic_approver_is_self_approval(self):
        verdict, rep = run(M("string b = 2;"), M(""),
                           _waiver("FIELD_REMOVED_UNRESERVED", "p.M.b",
                                   approver="álice", requester="alice"))
        self.assertIn("WAIVER_INVALID", checks(rep))
        verdict, rep = run(M("string b = 2;"), M(""),
                           _waiver("FIELD_REMOVED_UNRESERVED", "p.M.b",
                                   approver="Renée", requester="renee"))
        self.assertIn("WAIVER_INVALID", checks(rep))

    def test_strict_expiry_format(self):
        for bad in ("20270115", "2027-1-15", "2027/01/15", "2026-3-1"):
            verdict, rep = run(M("string b = 2;"), M(""),
                               _waiver("FIELD_REMOVED_UNRESERVED", "p.M.b",
                                       expires=bad))
            self.assertIn("WAIVER_INVALID", checks(rep), bad)

    def test_remediation_plan_keeps_distinct_findings(self):
        old = M('int32 a = 1; reserved "alpha", "beta";')
        verdict, rep = run(old, M("int32 a = 1;"))
        plan = g.remediation_plan(rep)
        subjects = [step["subject"] for step in plan
                    if step["check"] == "RESERVED_NAME_REMOVED"]
        self.assertEqual(sorted(subjects),
                         ["p.M.reserved_name_alpha", "p.M.reserved_name_beta"])


class ValidationRound1Tests(unittest.TestCase):
    def validate(self, text, pol=None):
        s = g.parse_schema(text)
        p = g.validate_policy(pol) if pol else g.default_policy()
        rep = g.Report()
        g.validate_schema(rep, s, "new", p)
        return rep

    def test_proto2_unlabeled_field(self):
        rep = self.validate(M("int32 a = 1;", syntax="proto2"))
        self.assertIn("INVALID_LABEL", checks(rep))
        rep = self.validate('package p; message M { int32 a = 1; }')
        self.assertIn("INVALID_LABEL", checks(rep))  # proto2 assumed

    def test_proto2_oneof_and_map_unlabeled_ok(self):
        rep = self.validate(M("oneof o { int32 a = 1; } map<string, int32> m = 2;",
                              syntax="proto2"))
        self.assertNotIn("INVALID_LABEL", checks(rep))

    def test_default_ranges(self):
        bad = [("uint32", "-1"), ("uint64", "-1"), ("fixed32", "-1"),
               ("int32", "9999999999"), ("int32", "2147483648"),
               ("int32", "-2147483649"), ("int64", "9223372036854775808"),
               ("uint32", "4294967296"), ("float", "1e999"),
               ("float", "1e39"), ("double", "1e999"), ("double", "-1e999"),
               ("bool", "1"), ("string", "SOME_IDENT"), ("bytes", "3"),
               ("int32", "1.5"), ("int32", '"x"')]
        for typ, val in bad:
            rep = self.validate(M(f"optional {typ} a = 1 [default = {val}];",
                                  syntax="proto2"))
            self.assertIn("INVALID_OPTION_VALUE", checks(rep), (typ, val))

    def test_default_ranges_ok(self):
        good = [("uint32", "4294967295"), ("int32", "-2147483648"),
                ("int32", "0x7fffffff"), ("uint64", "18446744073709551615"),
                ("float", "inf"), ("float", "-inf"), ("double", "nan"),
                ("float", "3.4e38"), ("double", "1e308"), ("bool", "true"),
                ("int64", "-9223372036854775808")]
        for typ, val in good:
            rep = self.validate(M(f"optional {typ} a = 1 [default = {val}];",
                                  syntax="proto2"))
            self.assertNotIn("INVALID_OPTION_VALUE", checks(rep), (typ, val))

    def test_default_enum_numeric_bad(self):
        rep = self.validate(M("optional E a = 1 [default = 1];", syntax="proto2",
                              extra="enum E { Z = 0; A = 1; }"))
        self.assertIn("INVALID_OPTION_VALUE", checks(rep))

    def test_extensions_in_proto3(self):
        rep = self.validate(M("extensions 100 to 199;"))
        self.assertIn("EXTENSIONS_NOT_ALLOWED", checks(rep))
        rep = self.validate(M("extensions 100 to 199;", syntax="proto2"))
        self.assertNotIn("EXTENSIONS_NOT_ALLOWED", checks(rep))

    def test_enum_value_scope_collision_two_enums(self):
        rep = self.validate('syntax="proto3"; package p; '
                            'enum E { Z = 0; SHARED = 1; } '
                            'enum F { F_ZERO = 0; SHARED = 1; }')
        self.assertIn("DUPLICATE_ENUM_VALUE_NAME", checks(rep))

    def test_enum_value_vs_sibling_type(self):
        rep = self.validate('syntax="proto3"; package p; message SHARED {} '
                            'enum E { Z = 0; SHARED = 1; }')
        self.assertIn("DUPLICATE_ENUM_VALUE_NAME", checks(rep))

    def test_nested_enum_value_vs_field(self):
        rep = self.validate(M("enum E { Z = 0; count = 1; } int32 count = 1;"))
        self.assertIn("DUPLICATE_ENUM_VALUE_NAME", checks(rep))

    def test_duplicate_field_options(self):
        for body in ('string a = 1 [json_name = "x", json_name = "y"];',
                     "repeated int32 a = 1 [packed = true, packed = false];"):
            rep = self.validate(M(body))
            self.assertIn("INVALID_OPTION_VALUE", checks(rep), body)
        rep = self.validate(M("optional int32 a = 1 [default = 1, default = 2];",
                              syntax="proto2"))
        self.assertIn("INVALID_OPTION_VALUE", checks(rep))

    def test_repeated_custom_option_ok(self):
        rep = self.validate(M("int32 a = 1 [(my.opt) = 1, (my.opt) = 2];"))
        self.assertNotIn("INVALID_OPTION_VALUE", checks(rep))

    def test_enum_reserved_overlap_and_duplicate_names(self):
        rep = self.validate('syntax="proto3"; package p; enum E { Z = 0; '
                            'reserved 5 to 8, 7 to 9; }')
        self.assertIn("ENUM_RESERVED_OVERLAP", checks(rep))
        rep = self.validate('syntax="proto3"; package p; enum E { Z = 0; '
                            'reserved "OLD", "OLD"; }')
        self.assertIn("ENUM_RESERVED_OVERLAP", checks(rep))

    def test_non_ascii_identifier_rejected(self):
        with self.assertRaises(g.InputError):
            g.parse_schema('syntax="proto3"; package p; message Café {}')
        with self.assertRaises(g.InputError):
            g.parse_schema(M("int32 café = 1;"))

    def test_field_and_oneof_same_name(self):
        rep = self.validate(M("int32 choice = 1; oneof choice { string a = 2; }"))
        self.assertIn("DUPLICATE_FIELD_NAME", checks(rep))

    def test_field_and_nested_type_same_name(self):
        rep = self.validate(M("message Inner { int32 x = 1; } int32 Inner = 1;"))
        self.assertIn("DUPLICATE_FIELD_NAME", checks(rep))

    def test_duplicate_import_and_file_option(self):
        rep = self.validate('syntax="proto3"; package p; import "a.proto"; '
                            'import "a.proto"; message M {}')
        self.assertIn("DUPLICATE_IMPORT", checks(rep))
        rep = self.validate('syntax="proto3"; package p; '
                            'option go_package = "example.com/a"; '
                            'option go_package = "example.com/b"; message M {}')
        self.assertIn("INVALID_OPTION_VALUE", checks(rep))


class ParserRound1Tests(unittest.TestCase):
    def test_custom_option_list(self):
        s = g.parse_schema('syntax="proto3"; package p; '
                           'option (my.opt) = [{a: 1}, {b: 2}]; '
                           'message M { int32 a = 1 [(my.tags) = ["x", "y"]]; }')
        self.assertIn("p.M", s.messages)

    def test_bom_and_form_feed(self):
        s = g.parse_schema('\ufeffsyntax="proto3";\fpackage p;\fmessage M { int32 a = 1; }')
        self.assertIn("p.M", s.messages)

    def test_big_unicode_escape(self):
        s = g.parse_schema(M(r'string a = 1 [json_name = "\U0001F600"];'))
        self.assertEqual(s.messages["p.M"].fields[0].json_name, "\U0001F600")

    def test_mismatched_aggregate_brackets(self):
        with self.assertRaises(g.InputError):
            g.parse_schema('syntax="proto3"; package p; '
                           'option (my.opt) = { a: < b: 1 }; message M {}')
        s = g.parse_schema('syntax="proto3"; package p; '
                           'option (my.opt) = { a: < b: 1 > }; message M {}')
        self.assertIn("p.M", s.messages)

    def test_syntax_must_be_first(self):
        with self.assertRaises(g.InputError):
            g.parse_schema('package p; syntax="proto3"; message M {}')
        with self.assertRaises(g.InputError):
            g.parse_schema('message M {} syntax="proto3";')
        s = g.parse_schema('; syntax="proto3"; package p; message M {}')
        self.assertIn("p.M", s.messages)

    def test_package_after_definition_applies_to_whole_file(self):
        a = g.parse_schema('syntax="proto3"; message M { int32 a = 1; } package p;')
        b = g.parse_schema('syntax="proto3"; package p; message M { int32 a = 1; }')
        self.assertIn("p.M", a.messages)
        self.assertEqual(g.fingerprint(a), g.fingerprint(b))


class FingerprintRound1Tests(unittest.TestCase):
    def fp(self, text):
        return g.fingerprint(g.parse_schema(text))

    def test_reserved_range_spelling_normalized(self):
        self.assertEqual(self.fp(M("reserved 2 to 3;")),
                         self.fp(M("reserved 2, 3;")))
        self.assertEqual(self.fp(M("reserved 2 to 4;")),
                         self.fp(M("reserved 2, 3, 4;")))
        a = 'syntax="proto3"; package p; enum E { Z = 0; reserved 2 to 3; }'
        b = 'syntax="proto3"; package p; enum E { Z = 0; reserved 2, 3; }'
        self.assertEqual(self.fp(a), self.fp(b))

    def test_default_representation_normalized(self):
        self.assertEqual(
            self.fp(M("optional double a = 1 [default = 1.0];", syntax="proto2")),
            self.fp(M("optional double a = 1 [default = 1.00];", syntax="proto2")))
        self.assertEqual(
            self.fp(M("optional int32 a = 1 [default = 16];", syntax="proto2")),
            self.fp(M("optional int32 a = 1 [default = 0x10];", syntax="proto2")))
        self.assertEqual(
            self.fp(M("optional int32 a = 1 [default = 010];", syntax="proto2")),
            self.fp(M("optional int32 a = 1 [default = 8];", syntax="proto2")))

    def test_default_representation_no_false_change(self):
        verdict, rep = field_case("optional double a = 1 [default = 1.0];",
                                  "optional double a = 1 [default = 1.00];",
                                  syntax="proto2")
        self.assertNotIn("DEFAULT_CHANGED", checks(rep))
        verdict, rep = field_case("optional int32 a = 1 [default = 16];",
                                  "optional int32 a = 1 [default = 0x10];",
                                  syntax="proto2")
        self.assertNotIn("DEFAULT_CHANGED", checks(rep))

    def test_explicit_json_name_implicit_same_fingerprint(self):
        self.assertEqual(self.fp(M("string my_field = 1;")),
                         self.fp(M('string my_field = 1 [json_name = "myField"];')))

    def test_explicit_packed_proto3_implicit_same_fingerprint(self):
        self.assertEqual(self.fp(M("repeated int32 a = 1;")),
                         self.fp(M("repeated int32 a = 1 [packed = true];")))
        self.assertNotEqual(self.fp(M("repeated int32 a = 1;")),
                            self.fp(M("repeated int32 a = 1 [packed = false];")))

    def test_check_evaluations_honest_name(self):
        verdict, rep = field_case("int32 a = 1;", "int32 a = 1; string b = 2;")
        summary = g.summary(rep)
        self.assertIn("check_evaluations", summary)
        self.assertNotIn("checks_run", summary)
        self.assertGreater(summary["check_evaluations"], 0)


# ------------------------------------------------------- improvement round 2
class StandardOptionCompareTests(unittest.TestCase):
    def fp(self, text):
        return g.fingerprint(g.parse_schema(text))

    def assert_option(self, old, new, check="OPTION_CHANGED",
                      severity="warning"):
        verdict, rep = run(old, new)
        self.assertEqual(sev_of(rep, check), [severity], (old, new))
        self.assertNotEqual(self.fp(old), self.fp(new), (old, new))
        return verdict, rep

    def test_message_set_wire_format_breaking(self):
        old = M("option message_set_wire_format = true; int32 a = 1;")
        new = M("int32 a = 1;")
        verdict, rep = self.assert_option(old, new, severity="breaking")
        self.assertEqual(verdict, "FAIL")
        verdict, rep = self.assert_option(new, old, severity="breaking")
        self.assertEqual(verdict, "FAIL")

    def test_map_entry_option_breaking(self):
        old = M("option map_entry = true; string key = 1; int32 value = 2;")
        new = M("string key = 1; int32 value = 2;")
        verdict, rep = self.assert_option(old, new, severity="breaking")
        self.assertEqual(verdict, "FAIL")
        explicit_false = M("option map_entry = false; string key = 1; "
                           "int32 value = 2;")
        verdict, rep = self.assert_option(old, explicit_false,
                                          severity="breaking")
        self.assertEqual(verdict, "FAIL")

    def test_field_standard_options_warn(self):
        cases = [
            ("string a = 1 [ctype = CORD];", "string a = 1;"),
            ("string a = 1 [ctype = STRING_PIECE];",
             "string a = 1 [ctype = CORD];"),
            ("N a = 1 [lazy = true];", "N a = 1;"),
            ("N a = 1 [unverified_lazy = true];", "N a = 1;"),
            ("N a = 1 [weak = true];", "N a = 1;"),
            ("string a = 1 [debug_redact = true];", "string a = 1;"),
            ("string a = 1 [retention = RETENTION_SOURCE];",
             "string a = 1;"),
            ("string a = 1 [retention = RETENTION_RUNTIME];",
             "string a = 1 [retention = RETENTION_SOURCE];"),
        ]
        for old_f, new_f in cases:
            extra = "message N { int32 x = 1; }"
            old, new = M(old_f, extra=extra), M(new_f, extra=extra)
            verdict, rep = self.assert_option(old, new)
            self.assertEqual(verdict, "PASS_WITH_WARNINGS", old_f)
            # reverse direction is also a change
            verdict, rep = self.assert_option(new, old)
            self.assertEqual(verdict, "PASS_WITH_WARNINGS", old_f)

    def test_jstype_changed_warning(self):
        for old_f, new_f in (
                ("int64 a = 1 [jstype = JS_STRING];", "int64 a = 1;"),
                ("int64 a = 1;", "uint64 a = 1 [jstype = JS_NUMBER];"),
                ("sint64 a = 1 [jstype = JS_STRING];",
                 "sint64 a = 1 [jstype = JS_NUMBER];")):
            verdict, rep = self.assert_option(
                M(old_f), M(new_f), check="JSTYPE_CHANGED")
            self.assertEqual(verdict, "PASS_WITH_WARNINGS", old_f)
            self.assertNotIn("OPTION_CHANGED", checks(rep))

    def test_message_enum_rpc_standard_options_warn(self):
        self.assert_option(
            M("option no_standard_descriptor_accessor = true;"),
            M(""))
        self.assert_option(
            M("option deprecated_legacy_json_field_conflicts = true;"),
            M(""))
        self.assert_option(
            'syntax="proto3"; package p; enum E { option '
            'deprecated_legacy_json_field_conflicts = true; Z = 0; }',
            'syntax="proto3"; package p; enum E { Z = 0; }')
        self.assert_option(
            'syntax="proto3"; package p; enum E { Z = 0; '
            'A = 1 [debug_redact = true]; }',
            'syntax="proto3"; package p; enum E { Z = 0; A = 1; }')
        base = ('syntax="proto3"; package p; message Q {} service S { '
                'rpc C (Q) returns (Q) %s }')
        verdict, rep = self.assert_option(
            base % "{ option idempotency_level = IDEMPOTENT; }",
            base % ";")
        self.assertEqual(verdict, "PASS_WITH_WARNINGS")
        self.assert_option(
            base % "{ option idempotency_level = NO_SIDE_EFFECTS; }",
            base % "{ option idempotency_level = IDEMPOTENT; }")

    def test_extensions_verification_changed(self):
        old = M("extensions 100 to 199 [verification = UNVERIFIED];",
                syntax="proto2")
        new = M("extensions 100 to 199;", syntax="proto2")
        verdict, rep = self.assert_option(old, new)
        self.assertEqual(verdict, "PASS_WITH_WARNINGS")
        self.assertEqual(
            [f["subject"] for f in rep.findings
             if f["check"] == "OPTION_CHANGED"],
            ["p.M.extensions_100_to_199.option_verification"])

    def test_extensions_verification_overlap_split_merge_resize(self):
        # Regression: verification used to be compared only for
        # identically-spelled ranges, so splitting/merging/resizing
        # a range while flipping DECLARATION -> UNVERIFIED passed
        # clean. It is now compared over the old/new overlap, one
        # finding per maximal changed region.
        def ext(body):
            return M(body, syntax="proto2")

        cases = [
            # split, both halves flipped: one merged finding
            ("extensions 100 to 199;",
             "extensions 100 to 149 [verification = UNVERIFIED]; "
             "extensions 150 to 199 [verification = UNVERIFIED];",
             ["p.M.extensions_100_to_199.option_verification"]),
            # split, only the second half flipped
            ("extensions 100 to 199;",
             "extensions 100 to 149; "
             "extensions 150 to 199 [verification = UNVERIFIED];",
             ["p.M.extensions_150_to_199.option_verification"]),
            # merge of two DECLARATION ranges into UNVERIFIED
            ("extensions 100 to 149; extensions 150 to 199;",
             "extensions 100 to 199 [verification = UNVERIFIED];",
             ["p.M.extensions_100_to_199.option_verification"]),
            # merge where only one old part differed
            ("extensions 100 to 149 [verification = UNVERIFIED]; "
             "extensions 150 to 199;",
             "extensions 100 to 199 [verification = UNVERIFIED];",
             ["p.M.extensions_150_to_199.option_verification"]),
            # resize smaller: overlap flips, removed part keeps its
            # EXTENSIONS_RANGE_REMOVED warning (checked below)
            ("extensions 100 to 199;",
             "extensions 100 to 149 [verification = UNVERIFIED];",
             ["p.M.extensions_100_to_149.option_verification"]),
            # resize larger: only the overlap is a verification
            # change; the added part alone is not
            ("extensions 100 to 149;",
             "extensions 100 to 199 [verification = UNVERIFIED];",
             ["p.M.extensions_100_to_149.option_verification"]),
            # two disjoint changed regions: two unique subjects
            ("extensions 100 to 199; extensions 300 to 399;",
             "extensions 100 to 199 [verification = UNVERIFIED]; "
             "extensions 300 to 399 [verification = UNVERIFIED];",
             ["p.M.extensions_100_to_199.option_verification",
              "p.M.extensions_300_to_399.option_verification"]),
        ]
        for old_body, new_body, subjects in cases:
            verdict, rep = run(ext(old_body), ext(new_body))
            self.assertEqual(verdict, "PASS_WITH_WARNINGS", new_body)
            self.assertEqual(
                [f["subject"] for f in rep.findings
                 if f["check"] == "OPTION_CHANGED"],
                subjects, new_body)
            self.assertEqual(sev_of(rep, "OPTION_CHANGED"),
                             ["warning"] * len(subjects), new_body)
            # reverse direction is also caught over the overlap
            verdict, rep = run(ext(new_body), ext(old_body))
            self.assertEqual(
                sorted(f["subject"] for f in rep.findings
                       if f["check"] == "OPTION_CHANGED"),
                sorted(subjects), old_body)
        # shrink keeps the existing removed-range warning alongside
        verdict, rep = run(
            ext("extensions 100 to 199;"),
            ext("extensions 100 to 149 [verification = UNVERIFIED];"))
        self.assertIn("EXTENSIONS_RANGE_REMOVED", checks(rep))
        # the overlap finding is waivable by its exact subject
        verdict, rep = run(
            ext("extensions 100 to 199;"),
            ext("extensions 100 to 149; "
                "extensions 150 to 199 [verification = UNVERIFIED];"),
            _waiver("OPTION_CHANGED",
                    "p.M.extensions_150_to_199.option_verification"))
        self.assertEqual(verdict, "PASS_WITH_WAIVERS")

    def test_extensions_verification_no_change_split_merge_clean(self):
        def ext(body):
            return M(body, syntax="proto2")

        pairs = [
            # split with the same effective verification everywhere
            ("extensions 100 to 199 [verification = UNVERIFIED];",
             "extensions 100 to 149 [verification = UNVERIFIED]; "
             "extensions 150 to 199 [verification = UNVERIFIED];"),
            # merge, explicit DECLARATION == unset default
            ("extensions 100 to 149 [verification = DECLARATION]; "
             "extensions 150 to 199;",
             "extensions 100 to 199;"),
            # resize larger with unchanged verification on the overlap
            ("extensions 100 to 149 [verification = UNVERIFIED];",
             "extensions 100 to 199 [verification = UNVERIFIED];"),
        ]
        for old_body, new_body in pairs:
            for old, new in ((old_body, new_body), (new_body, old_body)):
                verdict, rep = run(ext(old), ext(new))
                self.assertNotIn("OPTION_CHANGED", checks(rep), new)
                if "EXTENSIONS_RANGE_REMOVED" not in checks(rep):
                    self.assertEqual(verdict, "PASS", new)
                    self.assertEqual(rep.findings, [], new)

    def test_explicit_default_option_is_unset(self):
        pairs = [
            (M("int64 a = 1 [jstype = JS_NORMAL];"), M("int64 a = 1;")),
            (M("string a = 1 [ctype = STRING, "
               "debug_redact = false, retention = RETENTION_UNKNOWN];"),
             M("string a = 1;")),
            (M("N a = 1 [lazy = false, unverified_lazy = false, "
               "weak = false];", extra="message N { int32 x = 1; }"),
             M("N a = 1;", extra="message N { int32 x = 1; }")),
            (M("option map_entry = false; "
               "option message_set_wire_format = false; int32 a = 1;"),
             M("int32 a = 1;")),
            ('syntax="proto3"; package p; message Q {} service S { rpc C '
             '(Q) returns (Q) { option idempotency_level = '
             'IDEMPOTENCY_UNKNOWN; } }',
             'syntax="proto3"; package p; message Q {} service S { '
             'rpc C (Q) returns (Q); }'),
        ]
        for old, new in pairs:
            verdict, rep = run(old, new)
            self.assertNotIn("OPTION_CHANGED", checks(rep), old)
            self.assertNotIn("JSTYPE_CHANGED", checks(rep), old)
            self.assertEqual(self.fp(old), self.fp(new), old)
            self.assertEqual(verdict, "PASS", old)

    def test_disable_option_changed_is_weakening(self):
        # OPTION_CHANGED has breaking instances, so disabling or
        # downgrading it is weakening, like FILE_OPTION_CHANGED.
        old = M("option message_set_wire_format = true;")
        verdict, rep = run(old, M(""),
                           {"disabled_checks": ["OPTION_CHANGED"]})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertIn("OPTION_CHANGED", checks(rep))
        self.assertEqual(verdict, "FAIL")
        verdict, rep = run(old, M(""),
                           {"severity_overrides":
                            {"OPTION_CHANGED": "warning"}})
        self.assertIn("POLICY_WEAKENING", checks(rep))
        self.assertEqual(sev_of(rep, "OPTION_CHANGED"), ["breaking"])
        self.assertEqual(verdict, "FAIL")

    def test_disable_and_escalate_jstype(self):
        old, new = M("int64 a = 1 [jstype = JS_STRING];"), M("int64 a = 1;")
        verdict, rep = run(old, new, {"disabled_checks": ["JSTYPE_CHANGED"]})
        self.assertNotIn("JSTYPE_CHANGED", checks(rep))
        self.assertEqual(verdict, "PASS")
        verdict, rep = run(old, new, {"severity_overrides":
                                      {"JSTYPE_CHANGED": "breaking"}})
        self.assertEqual(sev_of(rep, "JSTYPE_CHANGED"), ["breaking"])
        self.assertEqual(verdict, "FAIL")

    def test_waive_option_and_jstype_findings(self):
        verdict, rep = run(M("string a = 1 [ctype = CORD];"),
                           M("string a = 1;"),
                           _waiver("OPTION_CHANGED",
                                   "p.M.a.option_ctype"))
        self.assertEqual(verdict, "PASS_WITH_WAIVERS")
        verdict, rep = run(M("option message_set_wire_format = true;"),
                           M(""),
                           _waiver("OPTION_CHANGED",
                                   "p.M.option_message_set_wire_format"))
        self.assertEqual(verdict, "PASS_WITH_WAIVERS")
        verdict, rep = run(M("int64 a = 1 [jstype = JS_STRING];"),
                           M("int64 a = 1;"),
                           _waiver("JSTYPE_CHANGED",
                                   "p.M.a.option_jstype"))
        self.assertEqual(verdict, "PASS_WITH_WAIVERS")


class InvalidOptionValidationTests(unittest.TestCase):
    def validate(self, text):
        s = g.parse_schema(text)
        rep = g.Report()
        g.validate_schema(rep, s, "new", g.default_policy())
        return rep

    def test_invalid_bare_options_every_context(self):
        cases = [
            M("int32 a = 1 [foo = 1];"),                       # field unknown
            M("repeated int32 a = 1 [packde = true];"),        # field typo
            M("int64 a = 1 [jstype = JS_BOGUS];"),              # bad enum value
            M("string a = 1 [ctype = BOGUS];"),
            M("string a = 1 [retention = BOGUS];"),
            M('int32 a = 1 [deprecated = "yes"];'),             # wrong kind
            M("option foo = true; int32 a = 1;"),              # message
            M("oneof o { int32 a = 1; option foo = true; }"),  # oneof
            'syntax="proto3"; package p; enum E { option foo = true; Z = 0; }',
            'syntax="proto3"; package p; enum E { Z = 0 [foo = true]; }',
            'syntax="proto3"; package p; enum E { Z = 0 [deprecated = "yes"]; }',
            'syntax="proto3"; package p; message Q {} service S { '
            'option foo = true; rpc C (Q) returns (Q); }',
            'syntax="proto3"; package p; message Q {} service S { '
            'rpc C (Q) returns (Q) { option foo = true; } }',
            'syntax="proto3"; package p; message Q {} service S { '
            'rpc C (Q) returns (Q) { option idempotency_level = BOGUS; } }',
            'syntax="proto3"; package p; message Q {} service S { '
            'rpc C (Q) returns (Q) { option idempotency_level = "x"; } }',
        ]
        for text in cases:
            rep = self.validate(text)
            self.assertIn("INVALID_OPTION_VALUE", checks(rep), text)
            self.assertIn("breaking", sev_of(rep, "INVALID_OPTION_VALUE"),
                          text)
            verdict, _rep = run(text, text)
            self.assertEqual(verdict, "FAIL", text)

    def test_option_on_wrong_field_kind(self):
        cases = [
            M("int32 a = 1 [jstype = JS_STRING];"),
            M("string a = 1 [jstype = JS_STRING];"),
            M("map<string, int64> a = 1 [jstype = JS_STRING];"),
            M("int32 a = 1 [ctype = CORD];"),
            M("bool a = 1 [ctype = STRING];"),
            M("int32 a = 1 [lazy = true];"),
            M("string a = 1 [unverified_lazy = true];"),
            M("string a = 1 [weak = true];"),
            M("E a = 1 [lazy = true];", extra="enum E { Z = 0; }"),
            M("map<string, string> a = 1 [lazy = true];"),
        ]
        for text in cases:
            rep = self.validate(text)
            self.assertIn("INVALID_OPTION_VALUE", checks(rep), text)

    def test_option_on_right_field_kind_ok(self):
        cases = [
            M("int64 a = 1 [jstype = JS_STRING]; uint64 b = 2 "
              "[jstype = JS_NUMBER]; sint64 c = 3 [jstype = JS_STRING]; "
              "fixed64 d = 4 [jstype = JS_STRING]; sfixed64 e = 5 "
              "[jstype = JS_STRING];"),
            M("string a = 1 [ctype = CORD]; bytes b = 2 [ctype = STRING]; "
              "repeated string c = 3 [ctype = STRING_PIECE];"),
            M("N a = 1 [lazy = true, weak = false]; "
              "repeated N b = 2 [unverified_lazy = true];",
              extra="message N { int32 x = 1; }"),
            M("google.protobuf.Timestamp a = 1 [lazy = true];"),
            # unresolved imported type: cannot be proven non-message
            M("Imported a = 1 [lazy = true];"),
            M("int32 a = 1 [(my.custom) = true];"),
        ]
        for text in cases:
            rep = self.validate(text)
            self.assertNotIn("INVALID_OPTION_VALUE", checks(rep), text)

    def test_idempotency_bogus_cli_exit_1(self):
        text = ('syntax="proto3"; package p; message Q {} service S { '
                'rpc C (Q) returns (Q) { option idempotency_level = '
                'BOGUS; } }')
        fh = tempfile.NamedTemporaryFile("w", suffix=".proto", delete=False)
        fh.write(text); fh.close()
        self.addCleanup(os.unlink, fh.name)
        r = subprocess.run([sys.executable, SCRIPT, "validate", fh.name],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("INVALID_OPTION_VALUE", r.stdout)


class ExtensionsReservedMapEntryTests(unittest.TestCase):
    def validate(self, text):
        s = g.parse_schema(text)
        rep = g.Report()
        g.validate_schema(rep, s, "new", g.default_policy())
        return rep

    def test_extensions_spanning_protobuf_reserved_band_ok(self):
        for body in ("extensions 1000 to max;", "extensions 1 to max;",
                     "extensions 19000 to 19999;",
                     "extensions 100 to 200, 300 to max;"):
            rep = self.validate(M(body, syntax="proto2"))
            self.assertNotIn("INVALID_EXTENSIONS_RANGE", checks(rep), body)
            verdict, _rep = run(M(body, syntax="proto2"),
                                M(body, syntax="proto2"))
            self.assertEqual(verdict, "PASS", body)

    def test_extensions_still_validated(self):
        for body in ("extensions 0 to 10;", "extensions 10 to 5;",
                     "extensions 1 to 536870912;"):
            rep = self.validate(M(body, syntax="proto2"))
            self.assertIn("INVALID_EXTENSIONS_RANGE", checks(rep), body)
        rep = self.validate(M("optional int32 a = 150; "
                              "extensions 100 to 199;", syntax="proto2"))
        self.assertIn("EXTENSIONS_OVERLAP", checks(rep))
        rep = self.validate(M("reserved 150; extensions 100 to 199;",
                              syntax="proto2"))
        self.assertIn("EXTENSIONS_OVERLAP", checks(rep))

    def test_invalid_reserved_names(self):
        for bad in ('"foo bar"', '"123abc"', '""', '"foo-bar"'):
            rep = self.validate(M(f"int32 a = 1; reserved {bad};"))
            self.assertIn("INVALID_RESERVED_NAME", checks(rep), bad)
            rep = self.validate(
                f'syntax="proto3"; package p; enum E {{ Z = 0; '
                f'reserved {bad}; }}')
            self.assertIn("INVALID_RESERVED_NAME", checks(rep), bad)
            verdict, _rep = run(M(f"reserved {bad};"), M(f"reserved {bad};"))
            self.assertEqual(verdict, "FAIL", bad)
        rep = self.validate(M('int32 a = 1; reserved "old_field", "_x2";'))
        self.assertNotIn("INVALID_RESERVED_NAME", checks(rep))
        # a duplicated invalid name yields one INVALID_RESERVED_NAME
        rep = self.validate(M('reserved "foo bar", "foo bar";'))
        self.assertEqual(
            len([f for f in rep.findings
                 if f["check"] == "INVALID_RESERVED_NAME"]), 1)

    def test_map_entry_name_collision(self):
        cases = [
            # explicit nested message with the generated name
            M("map<string, string> attrs = 1; message AttrsEntry { "
              "string key = 1; string value = 2; }"),
            # CamelCase conversion of an underscored field name
            M("map<string, int32> my_attrs = 1; message MyAttrsEntry {}"),
            # explicit nested enum / service with the generated name
            M("map<string, string> attrs = 1; enum AttrsEntry { Z = 0; }"),
            # two map fields generating the same entry name
            M("map<string, int32> my_attrs = 1; "
              "map<string, int32> myAttrs = 2;"),
            # field / oneof with the generated name
            M("map<string, int32> attrs = 1; string AttrsEntry = 2;"),
            M("map<string, int32> attrs = 1; "
              "oneof AttrsEntry { string a = 2; }"),
        ]
        for text in cases:
            rep = self.validate(text)
            self.assertIn("MAP_ENTRY_NAME_COLLISION", checks(rep), text)
            verdict, _rep = run(text, text)
            self.assertEqual(verdict, "FAIL", text)
        for text in (M("map<string, string> attrs = 1;"),
                     M("message AttrsEntry { string key = 1; } "
                       "int32 a = 1;"),
                     M("map<string, int32> attrs = 1; "
                       "message OtherEntry {}")):
            rep = self.validate(text)
            self.assertNotIn("MAP_ENTRY_NAME_COLLISION", checks(rep), text)


class EnumAliasOrderTests(unittest.TestCase):
    def enum_case(self, old_body, new_body):
        return run(f'syntax="proto3"; package p; enum E {{ {old_body} }}',
                   f'syntax="proto3"; package p; enum E {{ {new_body} }}')

    def fp(self, body):
        return g.fingerprint(g.parse_schema(
            f'syntax="proto3"; package p; enum E {{ {body} }}'))

    def test_alias_reorder_warns_not_rename(self):
        old = "option allow_alias = true; Z = 0; A = 1; B = 1;"
        new = "option allow_alias = true; Z = 0; B = 1; A = 1;"
        verdict, rep = self.enum_case(old, new)
        self.assertEqual(sev_of(rep, "ENUM_ALIAS_ORDER_CHANGED"),
                         ["warning"])
        self.assertNotIn("ENUM_VALUE_RENAMED", checks(rep))
        self.assertNotIn("ENUM_VALUE_REMOVED", checks(rep))
        self.assertEqual(verdict, "PASS_WITH_WARNINGS")
        self.assertNotEqual(self.fp(old), self.fp(new))

    def test_enum_declaration_order_changes_fingerprint(self):
        self.assertNotEqual(self.fp("Z = 0; A = 1; B = 2;"),
                            self.fp("Z = 0; B = 2; A = 1;"))
        self.assertNotEqual(
            self.fp("option allow_alias = true; Z = 0; A = 1; B = 1;"),
            self.fp("option allow_alias = true; Z = 0; B = 1; A = 1;"))

    def test_prepended_alias_warns_appended_alias_info(self):
        old = "option allow_alias = true; Z = 0; A = 1;"
        verdict, rep = self.enum_case(
            old, "option allow_alias = true; Z = 0; B = 1; A = 1;")
        self.assertIn("ENUM_ALIAS_ORDER_CHANGED", checks(rep))
        self.assertEqual(verdict, "PASS_WITH_WARNINGS")
        verdict, rep = self.enum_case(
            old, "option allow_alias = true; Z = 0; A = 1; B = 1;")
        self.assertNotIn("ENUM_ALIAS_ORDER_CHANGED", checks(rep))
        self.assertIn("ENUM_VALUE_ADDED", checks(rep))
        self.assertEqual(verdict, "PASS")

    def test_alias_removal_reserved_name_still_fails(self):
        # Documented behavior: an alias removal cannot be fully
        # reserved (the number is still in use by the surviving
        # alias), so it stays breaking even with the name reserved;
        # reserving the number too overlaps the surviving alias.
        old = "option allow_alias = true; Z = 0; A = 1; B = 1;"
        verdict, rep = self.enum_case(
            old, 'option allow_alias = true; Z = 0; A = 1; reserved "B";')
        self.assertIn("ENUM_VALUE_REMOVED", checks(rep))
        self.assertNotIn("ENUM_VALUE_REMOVED_RESERVED", checks(rep))
        self.assertEqual(verdict, "FAIL")
        verdict, rep = self.enum_case(
            old, 'option allow_alias = true; Z = 0; A = 1; '
                 'reserved 1; reserved "B";')
        self.assertIn("ENUM_RESERVED_OVERLAP", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_two_aliases_to_one_new_name(self):
        verdict, rep = self.enum_case(
            "option allow_alias = true; Z = 0; A = 1; B = 1;",
            "Z = 0; C = 1;")
        renames = [f for f in rep.findings
                   if f["check"] == "ENUM_VALUE_RENAMED"]
        self.assertEqual(len(renames), 1)
        self.assertIn("ENUM_VALUE_REMOVED", checks(rep))
        subjects = [(f["check"], f["subject"]) for f in rep.findings]
        self.assertEqual(len(subjects), len(set(subjects)))
        self.assertEqual(verdict, "FAIL")

    def test_disable_alias_order_warning_allowed(self):
        verdict, rep = run(
            'syntax="proto3"; package p; enum E { option allow_alias = '
            'true; Z = 0; A = 1; B = 1; }',
            'syntax="proto3"; package p; enum E { option allow_alias = '
            'true; Z = 0; B = 1; A = 1; }',
            {"disabled_checks": ["ENUM_ALIAS_ORDER_CHANGED"]})
        self.assertNotIn("ENUM_ALIAS_ORDER_CHANGED", checks(rep))
        self.assertEqual(verdict, "PASS")


class NumberLiteralTests(unittest.TestCase):
    def test_30_digit_field_number_is_validation_fail(self):
        text = M("int32 a = 123456789012345678901234567890;")
        verdict, rep = run(text, text)
        self.assertIn("INVALID_FIELD_NUMBER", checks(rep))
        self.assertEqual(verdict, "FAIL")

    def test_overlong_number_literal_is_input_error(self):
        with self.assertRaises(g.InputError):
            g.parse_schema(M("int32 a = " + "9" * 41 + ";"))
        fh = tempfile.NamedTemporaryFile("w", suffix=".proto", delete=False)
        fh.write(M("int32 a = " + "9" * 50 + ";")); fh.close()
        self.addCleanup(os.unlink, fh.name)
        r = subprocess.run([sys.executable, SCRIPT, "validate", fh.name],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)


class DocsCatalogTests(unittest.TestCase):
    def test_protocol_table_lists_every_check_exactly(self):
        with open(os.path.join(ROOT, "docs", "protocol.md")) as fh:
            rows = {}
            for line in fh:
                if line.startswith("| `"):
                    cells = [c.strip() for c in line.strip().strip("|")
                             .split("|")]
                    rows[cells[0].strip("`")] = cells
        self.assertEqual(set(rows), set(g.CHECK_INFO))
        for cid, info in g.CHECK_INFO.items():
            cells = rows[cid]
            self.assertEqual(cells[1], info["severity"], cid)
            self.assertEqual(cells[2], info["category"], cid)
            self.assertEqual(cells[3],
                             "yes" if cid in g.HARD_FLOORS else "no", cid)
            self.assertEqual(cells[4], info["description"], cid)

    def test_skill_version_bumped(self):
        with open(os.path.join(ROOT, "SKILL.md")) as fh:
            self.assertIn("version: 1.2.1", fh.read())

    def test_masked_unknown_option_and_entry_name_no_leak(self):
        text = M("map<string, string> secret_attrs = 1; "
                 "message SecretAttrsEntry {} "
                 "int32 beta = 2 [secret_option = 1];",
                 package="acme.secretpkg")
        fh = tempfile.NamedTemporaryFile("w", suffix=".proto", delete=False)
        fh.write(text); fh.close()
        self.addCleanup(os.unlink, fh.name)
        r = subprocess.run([sys.executable, SCRIPT, "validate", fh.name,
                            "--masked", "--format", "json"],
                           capture_output=True, text=True)
        blob = r.stdout + r.stderr
        for ident in ("secret_option", "SecretAttrsEntry", "secret_attrs",
                      "secretpkg"):
            self.assertNotIn(ident, blob, ident)
        self.assertIn("MAP_ENTRY_NAME_COLLISION", blob)
        self.assertIn("INVALID_OPTION_VALUE", blob)
