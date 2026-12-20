"""Tests for graphql_guard. Runs under unittest and pytest."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import graphql_guard as gg  # noqa: E402

SCRIPT = os.path.join(ROOT, "scripts", "graphql_guard.py")
AS_OF = {"as_of": "2026-01-01"}


def ev(old, new, policy=None):
    pol = dict(AS_OF)
    if policy:
        pol.update(policy)
    return gg.evaluate(old, new, pol)


def codes(report):
    return {f["code"] for f in report["findings"]}


def sev(report, code):
    return {f["severity"] for f in report["findings"] if f["code"] == code}


Q = "type Query { a: String }\n"


class ParserTests(unittest.TestCase):
    def assertInputError(self, sdl):
        with self.assertRaises(gg.InputError):
            gg.parse_schema(sdl, "old")

    def test_minimal_schema_and_inferred_root(self):
        s = gg.parse_schema(Q)
        self.assertEqual(s.roots, {"query": "Query"})

    def test_descriptions_block_strings_comments_commas(self):
        s = gg.parse_schema('''
            # a comment
            """Block
               description"""
            type Query {
              "field desc"
              a(x: Int = 3, y: String = "hi\\n"): String
              b: [String!]!
            }
        ''')
        self.assertIn("a", s.types["Query"].fields)

    def test_all_definition_kinds(self):
        s = gg.parse_schema("""
            schema { query: Q mutation: M }
            directive @tag(name: String!) repeatable on OBJECT | FIELD_DEFINITION
            scalar DateTime @specifiedBy(url: "https://example.com/dt")
            interface Node { id: ID! }
            type Q implements Node { id: ID! node: Node u: U e: E }
            type M { go(input: In): Boolean }
            type Other implements Node { id: ID! }
            union U = Q | Other
            enum E { A B }
            input In { x: Int = 1, e: E = A, nested: In2 = {y: [1, 2]} }
            input In2 { y: [Int!] }
        """)
        self.assertEqual(s.roots["mutation"], "M")
        self.assertTrue(s.directives["tag"].repeatable)

    def test_default_value_kinds(self):
        s = gg.parse_schema("""
            enum E { A }
            input In { a: Int = -3 b: Float = 1.5e3 c: Boolean = true
                       d: String = null e: E = A f: [Int] = [1, 2] }
            type Query { q(arg: In = {a: 1}): String }
        """)
        self.assertEqual(s.types["In"].fields["a"].default, ("int", -3))

    def test_extend_merges(self):
        s = gg.parse_schema(Q + "extend type Query { b: Int }\n"
                                "enum E { A }\nextend enum E { B }\n"
                                "union U = Query\ntype T { x: String }\n"
                                "extend union U = T\n")
        self.assertIn("b", s.types["Query"].fields)
        self.assertIn("B", s.types["E"].enum_values)
        self.assertIn("T", s.types["U"].union_members)

    def test_extend_before_base_allowed(self):
        s = gg.parse_schema("extend type Query { b: Int }\n" + Q)
        self.assertIn("b", s.types["Query"].fields)

    def test_extend_schema_and_scalar(self):
        s = gg.parse_schema("""
            schema { query: Query }
            scalar S
            type Query { a: S }
            type Mutation { m: String }
            extend schema { mutation: Mutation }
            extend scalar S @specifiedBy(url: "https://example.com/s")
        """)
        self.assertEqual(s.roots["mutation"], "Mutation")

    def test_duplicate_type_rejected(self):
        self.assertInputError(Q + Q)

    def test_duplicate_field_rejected(self):
        self.assertInputError("type Query { a: String a: Int }")

    def test_duplicate_arg_rejected(self):
        self.assertInputError("type Query { a(x: Int, x: Int): String }")

    def test_duplicate_enum_value_rejected(self):
        self.assertInputError(Q + "enum E { A A }")

    def test_duplicate_union_member_rejected(self):
        self.assertInputError(Q + "union U = Query | Query")

    def test_duplicate_directive_def_rejected(self):
        self.assertInputError(Q + "directive @d on OBJECT\ndirective @d on OBJECT")

    def test_empty_type_rejected(self):
        self.assertInputError("type Query { }")

    def test_type_without_fields_rejected(self):
        self.assertInputError("type Query")

    def test_empty_enum_rejected(self):
        self.assertInputError(Q + "enum E { }")

    def test_empty_document_rejected(self):
        self.assertInputError("# only a comment\n")

    def test_unknown_referenced_type_rejected(self):
        self.assertInputError("type Query { a: Missing }")

    def test_unknown_arg_type_rejected(self):
        self.assertInputError("type Query { a(x: Missing): String }")

    def test_extend_undefined_rejected(self):
        self.assertInputError(Q + "extend type Nope { b: Int }")

    def test_extend_kind_mismatch_rejected(self):
        self.assertInputError(Q + "extend input Query { b: Int }")

    def test_extend_adding_nothing_rejected(self):
        self.assertInputError(Q + "extend type Query")

    def test_reserved_names_rejected(self):
        self.assertInputError("type __Schema { a: String }")
        self.assertInputError("type Query { __typename: String }")

    def test_builtin_scalar_redefinition_rejected(self):
        self.assertInputError(Q + "scalar String")

    def test_builtin_directive_redefinition_rejected(self):
        self.assertInputError(Q + "directive @deprecated on OBJECT")

    def test_unknown_applied_directive_rejected(self):
        self.assertInputError("type Query @nope { a: String }")

    def test_directive_wrong_location_rejected(self):
        self.assertInputError('type Query { a: String @specifiedBy(url: "x") }')

    def test_duplicate_nonrepeatable_directive_rejected(self):
        self.assertInputError(
            "directive @d on OBJECT\ntype Query @d @d { a: String }")

    def test_repeatable_directive_twice_ok(self):
        gg.parse_schema("directive @d repeatable on OBJECT\n"
                        "type Query @d @d { a: String }")

    def test_directive_missing_required_arg_rejected(self):
        self.assertInputError("type Query { a: String @deprecated(reason: 3) }")
        self.assertInputError("scalar S @specifiedBy\n" + Q)

    def test_directive_unknown_arg_rejected(self):
        self.assertInputError('scalar S @specifiedBy(url: "x", extra: 1)\n' + Q)

    def test_variable_in_default_rejected(self):
        self.assertInputError("type Query { a(x: Int = $v): String }")

    def test_fragment_spread_rejected(self):
        self.assertInputError("type Query { ...F }")

    def test_malformed_sdl_rejected(self):
        for bad in ("type Query { a String }", "type Query { a: }",
                    "query { a }", "type Query { a: String ",
                    "enum E { true }", "type Query { a: String! ! }",
                    "union U = ", "directive @d on NOPE_PLACE " + Q):
            self.assertInputError(bad)

    def test_bad_numbers_rejected(self):
        for bad in ("01", "1.", "1e", "-x"):
            self.assertInputError(f"type Query {{ a(x: Int = {bad}): String }}")

    def test_lone_surrogate_escape_rejected(self):
        self.assertInputError(r'type Query { a(x: String = "\uD800"): String }')

    def test_surrogate_pair_escape_ok(self):
        gg.parse_schema(r'type Query { a(x: String = "\uD83D\uDE00"): String }')

    def test_deep_type_wrappers_rejected(self):
        deep = "[" * 30 + "String" + "]" * 30
        self.assertInputError(f"type Query {{ a: {deep} }}")

    def test_deep_default_value_rejected(self):
        deep = "[" * 40 + "1" + "]" * 40
        self.assertInputError(f"type Query {{ a(x: [[[[Int]]]] = {deep}): String }}")

    def test_oversized_rejected(self):
        self.assertInputError("type Query { a: String }\n#" + "x" * (6 * 1024 * 1024))

    def test_invalid_utf8_rejected(self):
        with self.assertRaises(gg.InputError):
            gg.parse_schema(b"type Query { a: String }\xff")

    def test_default_value_type_checked(self):
        self.assertInputError('type Query { a(x: Int = "no"): String }')
        self.assertInputError("enum E { A }\ntype Query { a(x: E = B): String }")
        self.assertInputError("type Query { a(x: Int! = null): String }")
        self.assertInputError("type Query { a(x: Int = 9999999999): String }")

    def test_input_object_default_checked(self):
        self.assertInputError("input In { x: Int! }\n"
                              "type Query { a(i: In = {}): String }")
        self.assertInputError("input In { x: Int }\n"
                              "type Query { a(i: In = {y: 1}): String }")

    def test_single_value_list_coercion_default_ok(self):
        gg.parse_schema("type Query { a(x: [Int!] = 3): String }")


class ConsistencyTests(unittest.TestCase):
    def assertInputError(self, sdl):
        with self.assertRaises(gg.InputError):
            gg.parse_schema(sdl, "new")

    def test_input_type_in_output_position_rejected(self):
        self.assertInputError("input In { x: Int }\ntype Query { a: In }")

    def test_object_type_in_input_position_rejected(self):
        self.assertInputError("type Query { a(x: Query): String }")

    def test_union_member_must_be_object(self):
        self.assertInputError(Q + "enum E { A }\nunion U = Query | E")

    def test_implements_non_interface_rejected(self):
        self.assertInputError(Q + "type T implements Query { a: String }")

    def test_implementer_missing_interface_field_rejected(self):
        self.assertInputError("interface N { id: ID! }\n"
                              "type Query implements N { a: String }")

    def test_implementer_covariant_return_ok(self):
        gg.parse_schema("""
            interface N { node: N }
            type Query implements N { node: Query }
        """)

    def test_implementer_loosened_return_rejected(self):
        self.assertInputError("interface N { id: ID! }\n"
                              "type Query implements N { id: ID }")

    def test_implementer_arg_must_accept_interface_arg(self):
        gg.parse_schema("interface N { f(x: String!): String }\n"
                        "type Query implements N { f(x: String): String }")
        self.assertInputError("interface N { f(x: String): String }\n"
                              "type Query implements N { f(x: String!): String }")

    def test_implementer_extra_required_arg_rejected(self):
        self.assertInputError("interface N { f: String }\n"
                              "type Query implements N { f(x: Int!): String }")

    def test_transitive_interface_must_be_declared(self):
        self.assertInputError("""
            interface A { a: String }
            interface B implements A { a: String b: String }
            type Query implements B { a: String b: String }
        """)

    def test_interface_cycle_rejected(self):
        self.assertInputError("""
            interface A implements B { a: String b: String }
            interface B implements A { a: String b: String }
            type Query { a: String }
        """)

    def test_required_input_cycle_rejected(self):
        self.assertInputError(Q + "input A { b: B! }\ninput B { a: A! }")

    def test_nullable_input_cycle_ok(self):
        gg.parse_schema(Q + "input A { b: B }\ninput B { a: A }")

    def test_root_must_be_object(self):
        self.assertInputError("schema { query: E }\nenum E { A }")

    def test_oneof_rules(self):
        gg.parse_schema(Q + "input In @oneOf { a: String b: Int }")
        self.assertInputError(Q + "input In @oneOf { a: String! }")
        self.assertInputError(Q + 'input In @oneOf { a: String = "x" }')


class OutputRuleTests(unittest.TestCase):
    def test_identical_schemas_pass_clean(self):
        r = ev(Q, Q)
        self.assertEqual((r["verdict"], r["exit_code"]), ("PASS", 0))
        self.assertEqual(r["findings"], [])

    def test_field_removed_fails(self):
        r = ev("type Query { a: String b: Int }", Q)
        self.assertIn("field-removed", codes(r))
        self.assertEqual(r["exit_code"], 3)

    def test_field_added_info_pass(self):
        r = ev(Q, "type Query { a: String b: Int }")
        self.assertEqual(sev(r, "field-added"), {"info"})
        self.assertEqual(r["exit_code"], 0)

    def test_output_loosening_fails(self):
        r = ev("type Query { a: String! }", Q)
        self.assertEqual(sev(r, "field-type-changed"), {"fail"})

    def test_output_tightening_safe(self):
        r = ev(Q, "type Query { a: String! }")
        self.assertEqual(sev(r, "field-type-tightened"), {"info"})
        self.assertEqual(r["exit_code"], 0)

    def test_output_named_type_change_fails(self):
        r = ev(Q, "type Query { a: Int }")
        self.assertIn("field-type-changed", codes(r))

    def test_output_list_reshape_fails(self):
        r = ev("type Query { a: [String] }", Q)
        self.assertIn("field-type-changed", codes(r))
        r = ev("type Query { a: [String!]! }", "type Query { a: [String]! }")
        self.assertIn("field-type-changed", codes(r))

    def test_output_inner_tightening_safe(self):
        r = ev("type Query { a: [String] }", "type Query { a: [String!]! }")
        self.assertEqual(r["exit_code"], 0)

    def test_type_removed_and_added(self):
        r = ev(Q + "type T { x: String }", Q + "type U { x: String }")
        self.assertEqual(sev(r, "type-removed"), {"fail"})
        self.assertEqual(sev(r, "type-added"), {"info"})

    def test_scalar_removed_fails(self):
        r = ev(Q + "scalar S", Q)
        self.assertIn("type-removed", codes(r))

    def test_type_kind_changed_fails(self):
        r = ev(Q + "type T { x: String }", Q + "input T { x: String }")
        self.assertEqual(sev(r, "type-kind-changed"), {"fail"})

    def test_interface_removed_from_type_fails(self):
        old = "interface N { id: ID! }\ntype Query implements N { id: ID! }"
        new = "interface N { id: ID! }\ntype Query { id: ID! }"
        self.assertIn("interface-removed-from-type", codes(ev(old, new)))

    def test_interface_added_to_type_info(self):
        old = "interface N { id: ID! }\ntype Query { id: ID! }"
        new = "interface N { id: ID! }\ntype Query implements N { id: ID! }"
        r = ev(old, new)
        self.assertEqual(sev(r, "interface-added-to-type"), {"info"})
        self.assertEqual(r["exit_code"], 0)

    def test_interface_field_added_warns(self):
        old = "interface N { id: ID! }\ntype Query implements N { id: ID! }"
        new = ("interface N { id: ID! label: String }\n"
               "type Query implements N { id: ID! label: String }")
        r = ev(old, new)
        self.assertEqual(sev(r, "interface-field-added"), {"warn"})
        self.assertEqual(r["exit_code"], 2)

    def test_interface_field_added_can_escalate_to_fail(self):
        old = "interface N { id: ID! }\ntype Query implements N { id: ID! }"
        new = ("interface N { id: ID! label: String }\n"
               "type Query implements N { id: ID! label: String }")
        r = ev(old, new, {"interface_field_addition_severity": "fail"})
        self.assertEqual(r["exit_code"], 3)

    def test_interface_field_removed_fails(self):
        old = ("interface N { id: ID! label: String }\n"
               "type Query implements N { id: ID! label: String }")
        new = "interface N { id: ID! }\ntype Query implements N { id: ID! label: String }"
        self.assertIn("field-removed", codes(ev(old, new)))

    def test_field_deprecated_warns_undeprecated_info(self):
        r = ev(Q, 'type Query { a: String @deprecated(reason: "old") }')
        self.assertEqual(sev(r, "field-deprecated"), {"warn"})
        self.assertEqual(r["exit_code"], 2)
        r = ev('type Query { a: String @deprecated }', Q)
        self.assertEqual(sev(r, "field-undeprecated"), {"info"})

    def test_union_member_removed_fails_added_warns(self):
        old = Q + "type T { x: String }\nunion U = Query | T"
        new = Q + "type T { x: String }\ntype V { x: String }\nunion U = Query | V"
        r = ev(old, new)
        self.assertEqual(sev(r, "union-member-removed"), {"fail"})
        self.assertEqual(sev(r, "union-member-added"), {"warn"})

    def test_union_addition_can_escalate(self):
        old = Q + "union U = Query"
        new = Q + "type V { x: String }\nunion U = Query | V"
        r = ev(old, new, {"union_addition_severity": "fail"})
        self.assertEqual(r["exit_code"], 3)

    def test_enum_output_value_removed_fails_added_warns(self):
        old = "enum E { A B }\ntype Query { e: E }"
        new = "enum E { A C }\ntype Query { e: E }"
        r = ev(old, new)
        self.assertEqual(sev(r, "enum-value-removed"), {"fail"})
        self.assertEqual(sev(r, "enum-value-added"), {"warn"})

    def test_enum_input_only_addition_info(self):
        old = "enum E { A }\ntype Query { q(e: E): String }"
        new = "enum E { A B }\ntype Query { q(e: E): String }"
        r = ev(old, new)
        self.assertEqual(sev(r, "enum-value-added"), {"info"})
        self.assertEqual(r["exit_code"], 0)

    def test_enum_both_positions_addition_warns(self):
        old = "enum E { A }\ntype Query { q(e: E): E }"
        new = "enum E { A B }\ntype Query { q(e: E): E }"
        self.assertEqual(sev(ev(old, new), "enum-value-added"), {"warn"})

    def test_enum_addition_can_escalate(self):
        old = "enum E { A }\ntype Query { e: E }"
        new = "enum E { A B }\ntype Query { e: E }"
        self.assertEqual(ev(old, new, {"enum_addition_severity": "fail"})["exit_code"], 3)

    def test_specified_by_change_warns(self):
        old = Q + 'scalar S @specifiedBy(url: "https://example.com/1")'
        new = Q + 'scalar S @specifiedBy(url: "https://example.com/2")'
        self.assertEqual(sev(ev(old, new), "scalar-specified-by-changed"), {"warn"})

    def test_applied_directive_change_warns(self):
        old = "directive @key(fields: String!) on OBJECT\n" + \
              'type Query @key(fields: "id") { a: String }'
        new = "directive @key(fields: String!) on OBJECT\n" + Q
        self.assertEqual(sev(ev(old, new), "applied-directive-changed"), {"warn"})


class InputRuleTests(unittest.TestCase):
    def test_arg_removed_fails(self):
        r = ev("type Query { a(x: Int): String }", Q)
        self.assertEqual(sev(r, "arg-removed"), {"fail"})

    def test_arg_added_required_fails(self):
        r = ev(Q, "type Query { a(x: Int!): String }")
        self.assertEqual(sev(r, "arg-added-required"), {"fail"})

    def test_arg_added_optional_info(self):
        for added in ("x: Int", "x: Int = 3", "x: Int! = 3"):
            r = ev(Q, f"type Query {{ a({added}): String }}")
            self.assertEqual(sev(r, "arg-added-optional"), {"info"}, added)
            self.assertEqual(r["exit_code"], 0, added)

    def test_arg_tightening_fails_loosening_safe(self):
        r = ev("type Query { a(x: Int): String }",
               "type Query { a(x: Int!): String }")
        self.assertEqual(sev(r, "arg-type-changed"), {"fail"})
        r = ev("type Query { a(x: Int!): String }",
               "type Query { a(x: Int): String }")
        self.assertEqual(sev(r, "arg-type-loosened"), {"info"})
        self.assertEqual(r["exit_code"], 0)

    def test_arg_named_change_and_list_reshape_fail(self):
        self.assertIn("arg-type-changed", codes(ev(
            "type Query { a(x: Int): String }", "type Query { a(x: String): String }")))
        self.assertIn("arg-type-changed", codes(ev(
            "type Query { a(x: [Int]): String }", "type Query { a(x: Int): String }")))

    def test_arg_default_changed_warns(self):
        r = ev("type Query { a(x: Int = 1): String }",
               "type Query { a(x: Int = 2): String }")
        self.assertEqual(sev(r, "arg-default-changed"), {"warn"})
        self.assertEqual(r["exit_code"], 2)

    def test_arg_default_added_warns(self):
        r = ev("type Query { a(x: Int): String }",
               "type Query { a(x: Int = 2): String }")
        self.assertEqual(sev(r, "arg-default-added"), {"warn"})

    def test_arg_default_removed_nullable_warns_nonnull_fails(self):
        r = ev("type Query { a(x: Int = 1): String }",
               "type Query { a(x: Int): String }")
        self.assertEqual(sev(r, "arg-default-removed"), {"warn"})
        r = ev("type Query { a(x: Int! = 1): String }",
               "type Query { a(x: Int!): String }")
        self.assertEqual(sev(r, "arg-default-removed"), {"fail"})

    def test_input_field_rules(self):
        old = Q + "input In { a: Int b: String }"
        r = ev(old, Q + "input In { a: Int }")
        self.assertEqual(sev(r, "input-field-removed"), {"fail"})
        r = ev(old, Q + "input In { a: Int b: String c: Int! }")
        self.assertEqual(sev(r, "input-field-added-required"), {"fail"})
        r = ev(old, Q + "input In { a: Int b: String c: Int = 1 }")
        self.assertEqual(sev(r, "input-field-added-optional"), {"info"})
        r = ev(old, Q + "input In { a: Int! b: String }")
        self.assertEqual(sev(r, "input-field-type-changed"), {"fail"})
        r = ev(Q + "input In { a: Int! }", Q + "input In { a: Int }")
        self.assertEqual(sev(r, "input-field-type-loosened"), {"info"})

    def test_input_field_default_rules(self):
        r = ev(Q + "input In { a: Int = 1 }", Q + "input In { a: Int = 2 }")
        self.assertEqual(sev(r, "input-field-default-changed"), {"warn"})
        r = ev(Q + "input In { a: Int! = 1 }", Q + "input In { a: Int! }")
        self.assertEqual(sev(r, "input-field-default-removed"), {"fail"})

    def test_arg_deprecated_warns(self):
        r = ev("type Query { a(x: Int): String }",
               "type Query { a(x: Int @deprecated): String }")
        self.assertEqual(sev(r, "arg-deprecated"), {"warn"})


class DirectiveAndRootTests(unittest.TestCase):
    def test_directive_removed_fails_added_info(self):
        r = ev(Q + "directive @d on OBJECT", Q + "directive @e on OBJECT")
        self.assertEqual(sev(r, "directive-removed"), {"fail"})
        self.assertEqual(sev(r, "directive-added"), {"info"})

    def test_directive_location_removed_fails_added_info(self):
        r = ev(Q + "directive @d on OBJECT | FIELD_DEFINITION",
               Q + "directive @d on OBJECT | ARGUMENT_DEFINITION")
        self.assertEqual(sev(r, "directive-location-removed"), {"fail"})
        self.assertEqual(sev(r, "directive-location-added"), {"info"})

    def test_directive_repeatable_removed_fails(self):
        r = ev(Q + "directive @d repeatable on OBJECT", Q + "directive @d on OBJECT")
        self.assertEqual(sev(r, "directive-repeatable-removed"), {"fail"})
        r = ev(Q + "directive @d on OBJECT", Q + "directive @d repeatable on OBJECT")
        self.assertEqual(sev(r, "directive-repeatable-added"), {"info"})

    def test_directive_arg_rules(self):
        r = ev(Q + "directive @d(x: Int) on OBJECT", Q + "directive @d on OBJECT")
        self.assertEqual(sev(r, "arg-removed"), {"fail"})
        r = ev(Q + "directive @d on OBJECT", Q + "directive @d(x: Int!) on OBJECT")
        self.assertEqual(sev(r, "arg-added-required"), {"fail"})

    def test_schema_applied_directive_change_warns(self):
        old = "directive @tag(name: String!) on SCHEMA\n" + \
              'schema @tag(name: "v1") { query: Query }\n' + Q
        new = "directive @tag(name: String!) on SCHEMA\n" + \
              "schema { query: Query }\n" + Q
        r = ev(old, new)
        self.assertEqual(sev(r, "applied-directive-changed"), {"warn"})

    def test_root_removed_and_changed_fail_added_info(self):
        old = "schema { query: Query mutation: Mutation }\n" + Q + \
              "type Mutation { m: String }\ntype Root { a: String }"
        new = "schema { query: Root }\n" + Q + \
              "type Mutation { m: String }\ntype Root { a: String }"
        r = ev(old, new)
        self.assertEqual(sev(r, "schema-root-removed"), {"fail"})
        self.assertEqual(sev(r, "schema-root-changed"), {"fail"})
        r = ev(Q, "schema { query: Query mutation: Mutation }\n" + Q +
               "type Mutation { m: String }")
        self.assertEqual(sev(r, "schema-root-added"), {"info"})
        self.assertEqual(r["exit_code"], 0)


class PolicyWaiverTests(unittest.TestCase):
    OLD = "type Query { a: String b: Int }"
    NEW = Q

    def waiver(self, **kw):
        w = {"code": "field-removed", "path": "Query.b", "requester": "dev-1",
             "approver": "lead-2", "reason": "no clients use it",
             "expires": "2026-03-01"}
        w.update(kw)
        return {"waivers": [w]}

    def test_waived_fail_is_pass_with_warnings_never_clean(self):
        r = ev(self.OLD, self.NEW, self.waiver())
        self.assertEqual((r["verdict"], r["exit_code"]), ("PASS_WITH_WARNINGS", 2))
        self.assertEqual(r["summary"]["waived"], 1)
        self.assertEqual(r["waivers"][0]["status"], "applied")

    def test_expired_waiver_finding_stands(self):
        r = ev(self.OLD, self.NEW, self.waiver(expires="2025-12-31"))
        self.assertEqual(r["exit_code"], 3)
        self.assertIn("waiver-expired", codes(r))

    def test_too_long_waiver_rejected(self):
        r = ev(self.OLD, self.NEW, self.waiver(expires="2027-06-01"))
        self.assertEqual(r["exit_code"], 3)
        self.assertIn("waiver-too-long", codes(r))

    def test_self_approved_waiver_rejected_normalized(self):
        r = ev(self.OLD, self.NEW, self.waiver(approver="Dev_1"))
        self.assertEqual(r["exit_code"], 3)
        self.assertIn("waiver-self-approved", codes(r))

    def test_unused_waiver_warns(self):
        r = ev(Q, Q, self.waiver())
        self.assertIn("waiver-unused", codes(r))
        self.assertEqual(r["exit_code"], 2)

    def test_non_waivable_codes_refused(self):
        old = Q + "type T { x: String }"
        new = Q + "input T { x: String }"
        r = ev(old, new, {"waivers": [{
            "code": "type-kind-changed", "path": "T", "requester": "a",
            "approver": "b", "reason": "r", "expires": "2026-03-01"}]})
        self.assertEqual(r["exit_code"], 3)
        self.assertIn("waiver-non-waivable", codes(r))

    def test_policy_weakening_clamped_and_fails(self):
        old = "enum E { A }\ntype Query { e: E }"
        new = "enum E { A B }\ntype Query { e: E }"
        r = ev(old, new, {"enum_addition_severity": "off"})
        self.assertEqual(sev(r, "policy-weakening"), {"fail"})
        self.assertEqual(sev(r, "enum-value-added"), {"warn"})  # clamped floor
        self.assertEqual(r["exit_code"], 3)

    def test_max_waiver_days_weakening_clamped(self):
        r = ev(self.OLD, self.NEW, {**self.waiver(expires="2026-12-01"),
                                    "max_waiver_days": 365})
        self.assertIn("policy-weakening", codes(r))
        self.assertIn("waiver-too-long", codes(r))  # clamped to 180

    def test_deprecation_grace_policy(self):
        old = "type Query { a: String b: Int @deprecated }"
        r = ev(old, Q)
        self.assertEqual(sev(r, "field-removed"), {"fail"})  # default: still FAIL
        r = ev(old, Q, {"require_deprecation_before_removal": True})
        self.assertEqual(sev(r, "field-removed"), {"warn"})
        self.assertEqual(r["exit_code"], 2)
        # non-deprecated removal stays FAIL even with the policy on
        r = ev(self.OLD, self.NEW, {"require_deprecation_before_removal": True})
        self.assertEqual(sev(r, "field-removed"), {"fail"})

    def test_policy_unknown_key_null_wrong_type_rejected(self):
        for bad in ({"nope": 1}, {"enum_addition_severity": None},
                    {"max_waiver_days": "180"}, {"max_waiver_days": True},
                    {"require_deprecation_before_removal": "yes"},
                    {"enum_addition_severity": "blocker"},
                    {"as_of": "2026-13-01"}, {"waivers": {}},
                    {"waivers": [{"code": "x"}]}):
            with self.assertRaises(gg.InputError, msg=str(bad)):
                gg.load_policy(bad)

    def test_duplicate_waiver_rejected(self):
        w = self.waiver()["waivers"][0]
        with self.assertRaises(gg.InputError):
            gg.load_policy({"waivers": [w, dict(w)]})

    def test_policy_json_duplicate_keys_and_nan_rejected(self):
        with self.assertRaises(gg.InputError):
            gg.parse_policy_json('{"as_of": "2026-01-01", "as_of": "2026-01-02"}')
        with self.assertRaises(gg.InputError):
            gg.parse_policy_json('{"max_waiver_days": NaN}')


class FingerprintMaskTests(unittest.TestCase):
    def test_fingerprint_order_insensitive(self):
        a = gg.parse_schema("type Query { a: String b: Int }\nenum E { A B }")
        b = gg.parse_schema("enum E { B A }\ntype Query { b: Int a: String }")
        self.assertEqual(gg.fingerprint_schema(a), gg.fingerprint_schema(b))

    def test_fingerprint_description_insensitive_but_deprecation_sensitive(self):
        a = gg.parse_schema('"one"\ntype Query { a: String }')
        b = gg.parse_schema('"two"\ntype Query { a: String }')
        c = gg.parse_schema("type Query { a: String @deprecated }")
        self.assertEqual(gg.fingerprint_schema(a), gg.fingerprint_schema(b))
        self.assertNotEqual(gg.fingerprint_schema(a), gg.fingerprint_schema(c))

    def test_fingerprint_default_object_key_order_insensitive(self):
        a = gg.parse_schema("input In { x: Int y: Int }\n"
                            "type Query { q(i: In = {x: 1, y: 2}): String }")
        b = gg.parse_schema("input In { y: Int x: Int }\n"
                            "type Query { q(i: In = {y: 2, x: 1}): String }")
        self.assertEqual(gg.fingerprint_schema(a), gg.fingerprint_schema(b))

    def test_masked_report_hides_identifiers_consistently(self):
        r = ev("type Query { secretField: String other: Int }",
               "type Query { other: Int }",
               {"waivers": [{"code": "field-removed", "path": "Query.secretField",
                             "requester": "alice", "approver": "bob",
                             "reason": "because reasons", "expires": "2026-03-01"}]})
        masked = gg.mask_report(r, "salt-1")
        blob = json.dumps(masked)
        for secret in ("secretField", "alice", "bob", "because reasons"):
            self.assertNotIn(secret, blob)
        self.assertEqual(masked["verdict"], "PASS_WITH_WARNINGS")
        # consistent pseudonym between finding and waiver path
        self.assertEqual(masked["findings"][0]["path"], masked["waivers"][0]["path"])

    def test_masked_requires_salt(self):
        with self.assertRaises(gg.InputError):
            gg.mask_report(ev(Q, Q), "")

    def test_masked_structural_lookalike_identifiers_are_masked(self):
        # User identifiers that merely spell structural words must not
        # stay readable: type `policy`/`schema`, fields `query`/`mutation`,
        # an argument named like a policy key, a custom directive.
        old = ("type Query { p: policy s: schema "
               "f(enum_addition_severity: Int): String }\n"
               "type policy { query: String mutation: Int keep: Int }\n"
               "type schema { query: String keep: Int }\n"
               "directive @query on OBJECT\n")
        new = ("type Query { p: policy s: schema f: String }\n"
               "type policy { keep: Int }\n"
               "type schema { keep: Int }\n")
        masked = gg.mask_report(ev(old, new), "salt-1")
        paths = [f["path"] for f in masked["findings"]]
        blob = json.dumps(paths)
        for leaked in ("policy", "schema", "query", "mutation",
                       "enum_addition_severity"):
            self.assertNotIn(leaked, blob)
        self.assertTrue(all(pth.startswith(("id-", "@id-"))
                            for pth in paths), paths)

    def test_masked_true_structural_positions_stay_readable(self):
        old = ("schema { query: Query mutation: M }\n"
               "type Query { a: String }\ntype M { m: String }\n"
               "directive @tag on OBJECT | FIELD_DEFINITION\n")
        new = ("schema { query: Query }\n"
               "type Query { a: String }\n"
               "directive @tag on OBJECT\n")
        r = ev(old, new, {"enum_addition_severity": "info"})
        masked = gg.mask_report(r, "salt-1")
        by_code = {f["code"]: f["path"] for f in masked["findings"]}
        self.assertEqual(by_code["schema-root-removed"], "schema.mutation")
        self.assertEqual(by_code["policy-weakening"],
                         "policy.enum_addition_severity")
        loc = by_code["directive-location-removed"]
        self.assertTrue(loc.startswith("@id-"), loc)
        self.assertTrue(loc.endswith(".FIELD_DEFINITION"), loc)
        self.assertNotIn("tag", loc)

    def test_masked_fingerprints_are_salted(self):
        r = ev(Q, Q, {"as_of": "2026-01-01"})
        masked = gg.mask_report(r, "salt-1")
        for key in ("old", "new", "policy"):
            self.assertNotEqual(masked["fingerprints"][key],
                                r["fingerprints"][key])
            self.assertEqual(len(masked["fingerprints"][key]), 64)
        # Equality is preserved (old == new), a different salt differs.
        self.assertEqual(masked["fingerprints"]["old"],
                         masked["fingerprints"]["new"])
        other = gg.mask_report(r, "salt-2")
        self.assertNotEqual(other["fingerprints"]["old"],
                            masked["fingerprints"]["old"])


class CliTests(unittest.TestCase):
    def run_cli(self, *args, env=None):
        e = dict(os.environ)
        e.pop("GRAPHQL_GUARD_SALT", None)
        if env:
            e.update(env)
        return subprocess.run([sys.executable, SCRIPT, *args],
                              capture_output=True, text=True, env=e)

    def write(self, directory, name, content):
        path = os.path.join(directory, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path

    def test_examples_healthy_pass_breaking_fail(self):
        ex = os.path.join(ROOT, "examples")
        r = self.run_cli("check", os.path.join(ex, "old-healthy.graphql"),
                         os.path.join(ex, "new-healthy.graphql"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("VERDICT: PASS", r.stdout)
        r = self.run_cli("check", os.path.join(ex, "old-breaking.graphql"),
                         os.path.join(ex, "new-breaking.graphql"))
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("VERDICT: FAIL", r.stdout)
        for code in ("field-removed", "arg-added-required", "enum-value-removed",
                     "union-member-removed", "schema-root-removed",
                     "directive-removed", "type-kind-changed"):
            self.assertIn(code, r.stdout)

    def test_check_json_and_report_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            old = self.write(d, "old.graphql", "type Query { a: String b: Int }")
            new = self.write(d, "new.graphql", Q)
            r = self.run_cli("check", "--format", "json", old, new)
            self.assertEqual(r.returncode, 3)
            self.assertEqual(json.loads(r.stdout)["verdict"], "FAIL")
            r = self.run_cli("report", old, new)
            self.assertEqual(r.returncode, 0)
            self.assertIn("VERDICT: FAIL", r.stdout)

    def test_input_error_exit_1_no_traceback(self):
        with tempfile.TemporaryDirectory() as d:
            bad = self.write(d, "bad.graphql", "type Query { a: Missing }")
            good = self.write(d, "good.graphql", Q)
            r = self.run_cli("check", bad, good)
            self.assertEqual(r.returncode, 1)
            self.assertIn("INPUT ERROR", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_usage_error_exit_1_not_2(self):
        self.assertEqual(self.run_cli("check", "only-one").returncode, 1)
        self.assertEqual(self.run_cli().returncode, 1)
        self.assertEqual(self.run_cli("bogus").returncode, 1)

    def test_missing_file_exit_1(self):
        self.assertEqual(self.run_cli("validate", "/nonexistent/x.graphql").returncode, 1)

    def test_validate_fingerprint_template(self):
        with tempfile.TemporaryDirectory() as d:
            good = self.write(d, "good.graphql", Q)
            r = self.run_cli("validate", good)
            self.assertEqual(r.returncode, 0)
            self.assertIn("VALID", r.stdout)
            r1 = self.run_cli("fingerprint", good)
            r2 = self.run_cli("fingerprint", good)
            self.assertEqual(r1.returncode, 0)
            self.assertEqual(r1.stdout, r2.stdout)
            self.assertEqual(len(r1.stdout.strip()), 64)
            r = self.run_cli("template")
            self.assertEqual(r.returncode, 0)
            template = json.loads(r.stdout)
            gg.load_policy(template)  # template must be a valid policy

    def test_policy_file_and_masked_cli(self):
        with tempfile.TemporaryDirectory() as d:
            old = self.write(d, "old.graphql", "type Query { a: String b: Int }")
            new = self.write(d, "new.graphql", Q)
            pol = self.write(d, "policy.json", json.dumps({
                "as_of": "2026-01-01",
                "waivers": [{"code": "field-removed", "path": "Query.b",
                             "requester": "alice", "approver": "bob",
                             "reason": "unused", "expires": "2026-03-01"}]}))
            r = self.run_cli("check", "--policy", pol, old, new)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            r = self.run_cli("check", "--policy", pol, "--masked", old, new)
            self.assertEqual(r.returncode, 1)  # no salt
            r = self.run_cli("check", "--policy", pol, "--masked", old, new,
                             env={"GRAPHQL_GUARD_SALT": "s3cret-salt"})
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("alice", r.stdout)
            self.assertNotIn("Query.b", r.stdout)


class WaiverGranularityTests(unittest.TestCase):
    """One waiver must waive exactly one finding: every code that can fire
    more than once for one element names the sub-element in its path."""

    def waiver(self, code, path):
        return {"waivers": [{"code": code, "path": path, "requester": "dev-1",
                             "approver": "lead-2", "reason": "accepted",
                             "expires": "2026-03-01"}]}

    def test_union_member_paths_are_per_member(self):
        old = Q + "type A { x: String }\ntype B { x: String }\nunion U = Query | A | B"
        new = Q + "type A { x: String }\ntype B { x: String }\nunion U = Query"
        r = ev(old, new)
        self.assertEqual({f["path"] for f in r["findings"]
                          if f["code"] == "union-member-removed"}, {"U.A", "U.B"})
        r = ev(old, new, self.waiver("union-member-removed", "U.A"))
        self.assertEqual(r["summary"]["waived"], 1)
        self.assertEqual(r["exit_code"], 3)  # U.B still stands

    def test_union_member_added_path_names_member(self):
        old = Q + "union U = Query"
        new = Q + "type V { x: String }\nunion U = Query | V"
        r = ev(old, new)
        self.assertEqual([f["path"] for f in r["findings"]
                          if f["code"] == "union-member-added"], ["U.V"])

    def test_applied_directive_paths_are_per_directive(self):
        decl = ('directive @key(fields: String!) on OBJECT\n'
                'directive @tag(name: String!) on OBJECT\n')
        old = decl + 'type Query @key(fields: "id") @tag(name: "core") { a: String }'
        new = decl + Q
        r = ev(old, new)
        self.assertEqual({f["path"] for f in r["findings"]
                          if f["code"] == "applied-directive-changed"},
                         {"Query.@key", "Query.@tag"})
        r = ev(old, new, self.waiver("applied-directive-changed", "Query.@key"))
        self.assertEqual(r["summary"]["waived"], 1)
        self.assertEqual(r["summary"]["unwaived_warn"], 1)  # @tag still stands

    def test_interface_paths_are_per_interface(self):
        decl = "interface N { id: ID! }\ninterface M { id: ID! }\n"
        old = decl + "type Query implements N & M { id: ID! }"
        new = decl + "type Query { id: ID! }"
        r = ev(old, new)
        self.assertEqual({f["path"] for f in r["findings"]
                          if f["code"] == "interface-removed-from-type"},
                         {"Query.M", "Query.N"})
        r = ev(old, new, self.waiver("interface-removed-from-type", "Query.N"))
        self.assertEqual(r["summary"]["waived"], 1)
        self.assertEqual(r["exit_code"], 3)  # Query.M still stands

    def test_directive_location_paths_are_per_location(self):
        old = Q + "directive @d on OBJECT | FIELD_DEFINITION | ARGUMENT_DEFINITION"
        new = Q + "directive @d on OBJECT"
        r = ev(old, new)
        self.assertEqual({f["path"] for f in r["findings"]
                          if f["code"] == "directive-location-removed"},
                         {"@d.ARGUMENT_DEFINITION", "@d.FIELD_DEFINITION"})
        r = ev(old, new, self.waiver("directive-location-removed",
                                     "@d.FIELD_DEFINITION"))
        self.assertEqual(r["summary"]["waived"], 1)
        self.assertEqual(r["exit_code"], 3)

    def test_policy_weakening_paths_are_per_key(self):
        r = ev(Q, Q, {"enum_addition_severity": "off",
                      "union_addition_severity": "info",
                      "max_waiver_days": 365})
        self.assertEqual({f["path"] for f in r["findings"]
                          if f["code"] == "policy-weakening"},
                         {"policy.enum_addition_severity",
                          "policy.union_addition_severity",
                          "policy.max_waiver_days"})

    def test_waiver_integrity_paths_name_target_code(self):
        w = lambda code: {"code": code, "path": "Query.b",  # noqa: E731
                          "requester": "dev-1", "approver": "lead-2",
                          "reason": "r", "expires": "2025-01-01"}
        r = ev(Q, Q, {"waivers": [w("field-removed"), w("arg-removed")]})
        self.assertEqual({f["path"] for f in r["findings"]
                          if f["code"] == "waiver-expired"},
                         {"Query.b#field-removed", "Query.b#arg-removed"})


class OneOfTests(unittest.TestCase):
    OLD = Q.replace("a: String", "q(i: In): String") + "input In { a: String b: Int }"

    def test_oneof_added_to_existing_input_fails(self):
        new = self.OLD.replace("input In", "input In @oneOf")
        r = ev(self.OLD, new)
        self.assertEqual(sev(r, "oneof-added"), {"fail"})
        self.assertEqual([f["path"] for f in r["findings"]
                          if f["code"] == "oneof-added"], ["In.@oneOf"])
        self.assertNotIn("applied-directive-changed", codes(r))
        self.assertEqual(r["exit_code"], 3)

    def test_oneof_removed_is_info(self):
        old = self.OLD.replace("input In", "input In @oneOf")
        r = ev(old, self.OLD)
        self.assertEqual(sev(r, "oneof-removed"), {"info"})
        self.assertEqual(r["exit_code"], 0)


class DefaultEquivalenceTests(unittest.TestCase):
    def assertNoDefaultFinding(self, old, new):
        r = ev(old, new)
        self.assertEqual([f for f in r["findings"] if "default" in f["code"]],
                         [], r["findings"])
        self.assertEqual(r["exit_code"], 0, r["findings"])

    def test_list_single_value_coercion_default_equal(self):
        self.assertNoDefaultFinding(
            "type Query { a(x: [Int] = 1): String }",
            "type Query { a(x: [Int] = [1]): String }")
        self.assertNoDefaultFinding(
            "type Query { a(x: [[Int]] = 1): String }",
            "type Query { a(x: [[Int]] = [[1]]): String }")

    def test_float_int_literal_default_equal(self):
        self.assertNoDefaultFinding(
            "type Query { a(x: Float = 1): String }",
            "type Query { a(x: Float = 1.0): String }")
        self.assertNoDefaultFinding(
            "type Query { a(x: [Float] = [1, 2.5]): String }",
            "type Query { a(x: [Float] = [1.0, 2.5]): String }")

    def test_negative_zero_default_equal(self):
        self.assertNoDefaultFinding(
            "type Query { a(x: Float = -0.0): String }",
            "type Query { a(x: Float = 0.0): String }")

    def test_id_int_literal_default_equal(self):
        self.assertNoDefaultFinding(
            "type Query { a(x: ID = 7): String }",
            'type Query { a(x: ID = "7"): String }')

    def test_input_object_default_coercion_equal(self):
        decl = "input In { xs: [Int] = 1 w: Float = 2 }\n"
        self.assertNoDefaultFinding(
            decl + "type Query { a(i: In = {xs: 1}): String }",
            decl + "type Query { a(i: In = {xs: [1], w: 2.0}): String }")

    def test_applied_directive_arg_coercion_equal(self):
        decl = "directive @d(w: Float = 1, xs: [Int] = 2) on OBJECT\n"
        r = ev(decl + "type Query @d { a: String }",
               decl + "type Query @d(w: 1.0, xs: [2]) { a: String }")
        self.assertEqual(r["findings"], [])

    def test_real_default_change_still_warns(self):
        for old, new in (
                ("type Query { a(x: [Int] = 1): String }",
                 "type Query { a(x: [Int] = [2]): String }"),
                ("type Query { a(x: Float = 1): String }",
                 "type Query { a(x: Float = 1.5): String }"),
                ("type Query { a(x: Float = -0.0): String }",
                 "type Query { a(x: Float = 0.5): String }")):
            self.assertEqual(sev(ev(old, new), "arg-default-changed"), {"warn"})

    def test_fingerprint_uses_coerced_defaults(self):
        pairs = [
            ("type Query { a(x: [Int] = 1): String }",
             "type Query { a(x: [Int] = [1]): String }"),
            ("type Query { a(x: Float = 1): String }",
             "type Query { a(x: Float = 1.0): String }"),
            ("type Query { a(x: Float = -0.0): String }",
             "type Query { a(x: Float = 0.0): String }"),
            ("type Query { a(x: ID = 7): String }",
             'type Query { a(x: ID = "7"): String }'),
            ("type Query { a: String @deprecated }",
             'type Query { a: String @deprecated(reason: "No longer supported") }'),
        ]
        for a, b in pairs:
            self.assertEqual(gg.fingerprint_schema(gg.parse_schema(a)),
                             gg.fingerprint_schema(gg.parse_schema(b)), (a, b))


class ParserRegressionTests(unittest.TestCase):
    def test_variable_length_unicode_escape_ok(self):
        s = gg.parse_schema(
            r'type Query { a(x: String = "\u{41}\u{1F600}\u{000042}"): String }')
        self.assertEqual(s.types["Query"].fields["a"].args["x"].default,
                         ("string", "A\U0001F600B"))
        # ...and it is the same default as the literal characters
        r = ev(r'type Query { a(x: String = "\u{41}"): String }',
               'type Query { a(x: String = "A"): String }')
        self.assertEqual(r["findings"], [])

    def test_variable_length_unicode_escape_invalid_rejected(self):
        for bad in (r"\u{}", r"\u{ZZ}", r"\u{D800}", r"\u{DFFF}",
                    r"\u{110000}", r"\u{FFFFFF}", r"\u{41", r"\u{4 1}"):
            with self.assertRaises(gg.InputError, msg=bad):
                gg.parse_schema(
                    'type Query { a(x: String = "' + bad + '"): String }')

    def test_schema_definition_without_query_root_rejected(self):
        with self.assertRaises(gg.InputError):
            gg.parse_schema("schema { mutation: Mutation }\n"
                            "type Mutation { m: String }")
        with self.assertRaises(gg.InputError):
            gg.parse_schema("schema { subscription: Sub }\n"
                            "type Sub { s: String }")
        # an extension may still supply the query root
        s = gg.parse_schema("schema { mutation: Mutation }\n" + Q +
                            "type Mutation { m: String }\n"
                            "extend schema { query: Query }")
        self.assertEqual(s.roots["query"], "Query")

    def test_interface_cycle_error_names_the_cycle(self):
        with self.assertRaises(gg.InputError) as cm:
            gg.parse_schema("""
                interface A implements B { a: String b: String }
                interface B implements A { a: String b: String }
                type Query { a: String }
            """)
        self.assertIn("cycle", str(cm.exception))
        self.assertNotIn("explicitly declare", str(cm.exception))

    def test_deprecated_reason_only_change_is_info(self):
        r = ev('type Query { a: String @deprecated(reason: "use b") }',
               'type Query { a: String @deprecated(reason: "use c") }')
        self.assertEqual(sev(r, "field-deprecation-reason-changed"), {"info"})
        self.assertEqual(r["exit_code"], 0)
        r = ev("enum E { A @deprecated(reason: \"x\") }\ntype Query { e: E }",
               "enum E { A @deprecated(reason: \"y\") }\ntype Query { e: E }")
        self.assertEqual(sev(r, "enum-value-deprecation-reason-changed"),
                         {"info"})
        r = ev('type Query { a(x: Int @deprecated(reason: "x")): String }',
               'type Query { a(x: Int @deprecated(reason: "y")): String }')
        self.assertEqual(sev(r, "arg-deprecation-reason-changed"), {"info"})

    def test_deprecated_implicit_vs_explicit_default_reason_no_finding(self):
        r = ev("type Query { a: String @deprecated }",
               'type Query { a: String @deprecated(reason: "No longer supported") }')
        self.assertEqual(r["findings"], [])


class MaskedCliErrorTests(unittest.TestCase):
    """Masked mode must scrub input errors on the real CLI (argv=None in
    __main__), not only when main() is called with an argv list."""

    def run_cli(self, *args):
        env = dict(os.environ)
        env["GRAPHQL_GUARD_SALT"] = "test-salt"
        return subprocess.run([sys.executable, SCRIPT, *args],
                              capture_output=True, text=True, env=env)

    def assertMaskedError(self, r, secret):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("invalid input (details suppressed in masked mode)",
                      r.stderr)
        self.assertNotIn(secret, r.stderr)
        self.assertNotIn(secret, r.stdout)
        self.assertNotIn("Traceback", r.stderr)

    def write(self, directory, name, content):
        path = os.path.join(directory, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path

    def test_masked_schema_error_scrubbed(self):
        with tempfile.TemporaryDirectory() as d:
            bad = self.write(d, "old.graphql",
                             "type Query { a: SecretMissingType }")
            good = self.write(d, "new.graphql", Q)
            self.assertMaskedError(
                self.run_cli("check", "--masked", bad, good),
                "SecretMissingType")

    def test_masked_policy_error_scrubbed(self):
        with tempfile.TemporaryDirectory() as d:
            old = self.write(d, "old.graphql", Q)
            new = self.write(d, "new.graphql", Q)
            pol = self.write(d, "policy.json", '{"secret_policy_key": 1}')
            self.assertMaskedError(
                self.run_cli("check", "--masked", "--policy", pol, old, new),
                "secret_policy_key")

    def test_masked_file_path_error_scrubbed(self):
        with tempfile.TemporaryDirectory() as d:
            good = self.write(d, "new.graphql", Q)
            missing = os.path.join(d, "secret-missing-file.graphql")
            self.assertMaskedError(
                self.run_cli("check", "--masked", missing, good),
                "secret-missing-file")


if __name__ == "__main__":
    unittest.main()
