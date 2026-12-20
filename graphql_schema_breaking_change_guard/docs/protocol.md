# GraphQL Schema Breaking-Change Guard — Protocol

This document is the normative catalog: input rules, finding codes and
severities, policy semantics, waiver rules, fingerprint, masking, and
limits. `SKILL.md` is the summary; where they differ, this file wins.

## 1. Inputs

Two SDL files (OLD = deployed, NEW = proposed) and an optional JSON policy.

### 1.1 SDL grammar coverage

Supported: `type`, `input`, `interface`, `enum`, `union`, `scalar`,
`directive`, `schema`, and `extend` for each of those (extensions may
appear before the base definition and are merged; extending an undefined
type, or with a mismatched kind, or adding nothing, is an input error).
Interface implementation lists use `implements A & B` (leading `&`
allowed). Union membership uses `= A | B` (leading `|` allowed). Fields may
declare arguments; arguments and input fields may declare constant default
values (int, float, string, block string, boolean, enum, null, list,
object) and directives. Descriptions (string/block string) may precede
definitions, fields, arguments, input fields, and enum values. Comments
and commas are insignificant. Strings support the standard escapes
including fixed `\uXXXX` (with surrogate pairs) and the current-spec
variable-length `\u{...}` escape (validated: hex digits only, code point
at most U+10FFFF, no surrogates). Nested list/Non-Null wrappers are supported
to depth 20; default values to depth 32.

Built-ins are predeclared and must not be redefined: scalars `String`,
`Int`, `Float`, `Boolean`, `ID`; directives `@include(if: Boolean!)` and
`@skip(if: Boolean!)` (executable locations only, so applying them in SDL
is a location error), `@deprecated(reason: String = "No longer supported")`
on `FIELD_DEFINITION | ARGUMENT_DEFINITION | INPUT_FIELD_DEFINITION |
ENUM_VALUE`, `@specifiedBy(url: String!)` on `SCALAR`, and `@oneOf` on
`INPUT_OBJECT`. Names beginning with `__` are reserved for introspection
and are rejected everywhere (types, fields, arguments, enum values,
directives); introspection types such as `__Schema` therefore cannot be
defined or referenced. A `schema` definition must declare a `query` root
(an `extend schema` may supply it); a schema definition with only
`mutation`/`subscription` is an input error. When no `schema` definition
exists, roots are inferred from object types named `Query`, `Mutation`,
`Subscription`.

### 1.2 Input errors (exit 1, no verdict)

Malformed SDL; duplicate type/field/argument/input-field/enum-value/
union-member/interface/directive-definition/schema-root definitions
(including duplicates introduced by extensions); empty type/interface/
input/enum/schema/argument-list definitions; unknown referenced types;
unknown applied directives (define federation/framework directives in the
SDL, as `printSchema` emits them); directive applications on a location
the definition does not allow; unknown or missing-required directive
arguments; duplicate application of a non-repeatable directive; variables
(`$x`) in constant values; fragment spreads; enum values named
`true`/`false`/`null`; invalid numbers (leading zeros, `1.`, `1e`);
unterminated strings; lone surrogates (raw, `\uD800`-style, or
`\u{D800}`-style escapes) and out-of-range `\u{...}` escapes; a `schema`
definition without a `query` root;
invalid UTF-8; files over 5 MB; more than 5,000 types or 2,000 members on
one type; wrapper/value nesting beyond the caps above.

Default and directive-argument values are type-checked: literal kind must
match the declared type (`Int` is signed 32-bit; `ID` accepts string or
int; custom scalars accept any constant), enum literals must be members,
input-object literals must use known fields and include every required
field (Non-Null without default), null is rejected for Non-Null, and a
single value coerces to a one-element list. `@oneOf` input values must set
exactly one non-null field.

### 1.3 Self-consistency (both schemas, exit 1)

- Output fields reference object/interface/union/enum/scalar types only;
  arguments, input fields, and directive arguments reference
  input/enum/scalar types only.
- Union members are object types. Schema roots are object types.
- `implements` targets are interfaces; no self-implementation; interface
  cycles are rejected; transitive interfaces must be declared explicitly.
- Implementers provide every interface field with a covariant return type
  (same named type, a subtype via interface implementation or union
  membership, Non-Null may be added, list shape preserved), accept every
  interface argument with a contravariant type (Non-Null may be removed),
  and declare any additional arguments as optional.
- Input objects have no cycle of required (Non-Null, non-list, no-default)
  fields. `@oneOf` fields are nullable with no defaults.
- Directive definition locations are valid GraphQL location names.

## 2. Comparison rules and finding codes

Severities: `fail` (breaking), `warn` (dangerous/behavior change), `info`
(safe, recorded for visibility). Verdict: any unwaived `fail` → FAIL (3);
else any unwaived `warn` or any waived finding → PASS_WITH_WARNINGS (2);
else PASS (0). Info findings never change the verdict.

Paths: `Type`, `Type.field`, `Type.field(arg:)`, `Input.field`,
`Enum.VALUE`, `Union.Member`, `Type.Interface` (interface added/removed),
`Element.@directive` (applied-directive and `@oneOf` changes, e.g.
`User.@key`, `Filter.@oneOf`), `@directive`, `@directive(arg:)`,
`@directive.LOCATION`, `schema.query`, `policy.<key>`. Every code that can
fire more than once for one element names the sub-element in its path, so
a waiver `(code, path)` always names exactly one finding.

### 2.1 Types and output positions

| Code | Severity | Meaning |
|---|---|---|
| `type-removed` | fail | type (incl. scalar) present in OLD, absent in NEW |
| `type-added` | info | new type |
| `type-kind-changed` | fail, non-waivable | e.g. object → input |
| `field-removed` | fail* | object/interface field removed |
| `field-added` | info | object field added |
| `interface-field-added` | warn/fail (policy) | field added to an interface; external implementers must provide it |
| `field-type-changed` | fail | named type changed, list reshaped, or Non-Null loosened |
| `field-type-tightened` | info | only Non-Null added (stronger guarantee) |
| `interface-removed-from-type` | fail | type no longer implements an interface (path `Type.Interface`) |
| `interface-added-to-type` | info | type now implements an interface (path `Type.Interface`) |
| `field-deprecated` / `field-undeprecated` | warn / info | `@deprecated` added/removed on a field |
| `field-deprecation-reason-changed` | info | still deprecated, only the reason text changed |
| `scalar-specified-by-changed` | warn | `@specifiedBy` URL added/removed/changed |
| `applied-directive-changed` | warn | custom applied directive added/removed/arguments changed (any element; one finding per directive name at path `Element.@directive`, all applications of that directive compared as a multiset) |

\* `field-removed` (and the other removal codes marked \* below) drops to
`warn` only when the element was `@deprecated` in OLD **and** policy
`require_deprecation_before_removal` is `true`.

### 2.2 Input positions (arguments, input fields, directive arguments)

An input is **required** iff its type is Non-Null and it has no default.
`arg-*` codes apply to field and directive arguments; `input-field-*`
codes apply to input-object fields, with identical semantics.

| Code | Severity | Meaning |
|---|---|---|
| `arg-removed` / `input-field-removed` | fail* | clients may still send it |
| `arg-added-required` / `input-field-added-required` | fail | existing payloads do not send it |
| `arg-added-optional` / `input-field-added-optional` | info | nullable, or Non-Null with a default |
| `arg-type-changed` / `input-field-type-changed` | fail | named type changed, list reshaped, or Non-Null tightened |
| `arg-type-loosened` / `input-field-type-loosened` | info | only Non-Null removed |
| `*-default-added` | warn | omitting clients now receive the default |
| `*-default-changed` | warn | behavior change for omitting clients |
| `*-default-removed` | warn, or fail if the type is Non-Null | Non-Null case: the input just became required |
| `arg-deprecated` / `input-field-deprecated` | warn | newly deprecated |
| `arg-undeprecated` / `input-field-undeprecated` | info | deprecation removed |
| `*-deprecation-reason-changed` | info | still deprecated, only the reason text changed (also `enum-value-deprecation-reason-changed`) |
| `oneof-added` | fail | `@oneOf` added to an existing input (path `Input.@oneOf`): payloads setting more than one field, or none, that were valid before now break |
| `oneof-removed` | info | `@oneOf` removed from an input: strictly more payloads are accepted |

Default values are compared under GraphQL input coercion for their
declared type, so semantically identical defaults produce no finding:
a single value equals the one-element list (`[Int] = 1` vs `[Int] = [1]`,
recursively), an int literal equals the float (`Float = 1` vs
`Float = 1.0`), `-0.0` equals `0.0`, an int literal equals the ID string
(`ID = 7` vs `ID = "7"`), and omitted input-object fields take their
declared defaults. The same coercion applies to applied-directive
arguments (omitted arguments take their declared defaults, so `@d` equals
`@d(x: <default>)` and `@deprecated` equals
`@deprecated(reason: "No longer supported")`). Custom scalars keep their
literal kind, since their coercion is unknown.

### 2.3 Enums and unions

| Code | Severity | Meaning |
|---|---|---|
| `enum-value-removed` | fail* | value removed |
| `enum-value-added` | warn/fail (policy); info if input-only | exhaustive clients may not handle it. Input-only = used only in input positions in both schemas |
| `enum-value-deprecated` / `enum-value-undeprecated` | warn / info | |
| `union-member-removed` | fail | member removed (path `Union.Member`) |
| `union-member-added` | warn/fail (policy) | member added (path `Union.Member`); exhaustive clients may not handle it |

### 2.4 Directive definitions and schema roots

| Code | Severity | Meaning |
|---|---|---|
| `directive-removed` | fail | definition removed |
| `directive-added` | info | definition added |
| `directive-location-removed` | fail | one finding per removed location (path `@directive.LOCATION`) |
| `directive-location-added` | info | one finding per added location (path `@directive.LOCATION`) |
| `directive-repeatable-removed` | fail | `repeatable` dropped |
| `directive-repeatable-added` | info | |
| `schema-root-removed` | fail, non-waivable | query/mutation/subscription root gone |
| `schema-root-changed` | fail, non-waivable | root points at a different type |
| `schema-root-added` | info | new root operation |
| `policy-weakening` | fail, non-waivable | policy tried to go below a hard floor; value clamped (one finding per key, path `policy.<key>`) |

Renames are not detected: a renamed type/field/value is a removal plus an
addition. Description-only changes produce no findings.

## 3. Policy

```json
{
  "as_of": "2026-01-01",
  "enum_addition_severity": "warn",
  "union_addition_severity": "warn",
  "interface_field_addition_severity": "warn",
  "max_waiver_days": 180,
  "require_deprecation_before_removal": false,
  "waivers": []
}
```

Unknown keys, `null` values, wrong types, duplicate JSON keys, and
`NaN`/`Infinity` are input errors. `as_of` (or `--as-of`) pins the date
waiver expiry is judged against; default is today.

Hard floors (policy may tighten, never weaken): the three
`*_addition_severity` keys accept `warn` or `fail`; `info`/`off`/`none`/
`ignore` produce a non-waivable `policy-weakening` FAIL and are clamped
to `warn`. `max_waiver_days` must be ≥ 1 and is capped at 180 the same
way. `require_deprecation_before_removal: true` enables the deprecation
grace described in §2.1; it never makes a non-deprecated removal pass.

## 4. Waivers

Each waiver: `{"code", "path", "requester", "approver", "reason",
"expires"}` — all required, non-empty strings (≤ 500 chars), `expires` a
`YYYY-MM-DD` date. Duplicate `(code, path)` waivers are an input error.

A waiver is **applied** only if: requester ≠ approver after
case/separator normalization; `expires` is after `as_of` and within
`max_waiver_days`; the code is waivable; and a `fail`/`warn` finding with
that exact code and path exists. Otherwise it is rejected with a warning
finding — `waiver-self-approved`, `waiver-expired`, `waiver-too-long`,
`waiver-non-waivable`, or `waiver-unused` — and the original finding
stands. Waiver-integrity findings carry path `<waiver path>#<target code>`
so two rejected waivers at the same path stay individually identifiable. Non-waivable codes: `policy-weakening`, `type-kind-changed`,
`schema-root-removed`, `schema-root-changed`, and all `waiver-*` codes.
Applied waivers keep their findings listed with `waived: true`, and the
verdict is at best PASS_WITH_WARNINGS.

## 5. Fingerprint

`fingerprint SCHEMA [--policy policy.json]` prints the SHA-256 of a
canonical JSON form: definitions, fields, arguments, enum values, union
members, interfaces, directive locations, applied directives, and
default-object keys are sorted; descriptions are excluded; deprecations
and defaults are included. Defaults and applied-directive arguments are
fingerprinted in coerced form (§2.2), so `[Int] = 1` and `[Int] = [1]`,
`Float = 1` and `Float = 1.0`, `-0.0` and `0.0`, and `@deprecated` and
`@deprecated(reason: "No longer supported")` fingerprint identically;
for custom scalars the literal kind is still distinguished.
Reordering a schema does not change its fingerprint; any contract change
does. With `--policy`, the policy JSON is folded into the hash. `check`
reports old/new schema fingerprints and, when a policy is supplied, a
policy fingerprint.

## 6. Masked reports

`--masked` requires a salt (`--salt` or `GRAPHQL_GUARD_SALT`); unsalted
masking is refused. Every identifier in finding/waiver paths is replaced
by `id-<10 hex>` = truncated salted SHA-256, consistently within the
report. Masking is position-aware, decided by the finding/waiver code
and the segment's place in the path, never by its value alone: a segment
stays readable only in a truly structural position (`schema.<op>` on a
schema-root finding, `policy.<key>` on a policy-weakening finding, the
location in `@<directive>.<LOCATION>` on a directive-location finding,
built-in directive names after `@`, and the target code after `#` in a
waiver-integrity path). A user type literally named `policy` or
`schema`, a field named `query`/`mutation`, an argument named like a
policy key, or a custom directive named like a location is therefore
still pseudonymized. The old/new schema fingerprints and the policy
fingerprint in a masked report are salted with the same salt (full
SHA-256 of salt + fingerprint), so a masked report cannot be used to
confirm a candidate schema or policy; fingerprint equality (old == new)
is preserved. Finding messages
become their code, remediation is dropped, and waiver
requester/approver/reason are pseudonymized. Verdict, severities, codes,
and counts remain. Input errors in masked mode print a generic line.

## 7. Summary denominators

`summary` reports, for old and new separately: type count, types by kind,
output-field count, input-field count, enum-value count, and
directive-definition count; plus compared counts (fields, arguments,
input fields, enum values, union members, directive definitions present
in both), finding totals by severity, waived count, and unwaived
fail/warn counts. JSON output (`--format json` / `--json`) carries the
same data deterministically (findings sorted by severity, path, code).

## 8. Commands and exit codes

| Command | Exit |
|---|---|
| `check OLD NEW [--policy P] [--format text\|json] [--masked] [--salt S] [--as-of D]` | 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL, 1 input/usage error |
| `report OLD NEW [...]` | 0 (verdict in output), 1 input error |
| `validate SCHEMA` | 0 valid, 1 input error |
| `fingerprint SCHEMA [--policy P]` | 0, 1 input error |
| `template` | 0; prints the policy template JSON |

## 9. Limits

5 MB per file; 5,000 types; 2,000 members per type; 200,000 tokens;
names ≤ 128 chars; type-wrapper depth ≤ 20; default-value depth ≤ 32;
dates 2000–2100. SDL only: executable documents are rejected. The gate
judges the declared contract only — not resolver behavior, authorization,
or which operations clients actually send.
