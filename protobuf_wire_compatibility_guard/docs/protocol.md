# Protocol: Protobuf Wire-Compatibility Guard

## Model

The tool tokenizes and parses both `.proto` files itself (proto2 + proto3
subset), validates each schema for self-consistency, then compares OLD to
NEW. Types are compared by package-relative name so a package rename is one
finding, not a cascade of removals; field identity is by number first, then
name; enum identity is by number and name (aliases handled); rpc identity is
by name. Relative type references resolve against enclosing scopes from the
innermost message outward to the package and root, exactly like protoc;
leading-dot references are absolute.

Anything outside the supported subset — protobuf **editions**, proto2
**groups**, **`extend` blocks**, unknown top-level constructs — is a
fail-closed input error (exit 2). There is no verdict, and in particular no
clean PASS, on input that was not fully parsed. The `syntax` declaration
must be the first statement (empty statements aside); a `package`
statement applies to the whole file wherever it appears. A UTF-8 BOM,
form-feed/vertical-tab whitespace, `\uXXXX`/`\UXXXXXXXX` string escapes,
and repeated custom-option lists (`[{a: 1}, {b: 2}]`) are accepted;
aggregate option brackets must match by kind (`{ a: < b: 1 }` is an input
error), and identifiers must be ASCII (`[a-zA-Z_][a-zA-Z0-9_]*`). Number
literals over 40 characters are an input error (exit 2); a merely
out-of-range number within that limit (for example a 30-digit field
number) parses and fails validation as `INVALID_FIELD_NUMBER` (exit 1).

Self-consistency validation covers, in either file: duplicate
field numbers/names/json_names, a field sharing a name with a oneof or a
nested type, enum values colliding in their enclosing scope (another
enum's value, a sibling type, a host message's field/oneof), invalid
field numbers, reserved overlaps including enum reserved ranges and
duplicate reserved names, invalid map keys, `required` in proto3,
unlabeled fields in proto2 (oneof and map fields excepted), `extensions`
in proto3, labels inside oneofs, `packed` on non-packable fields,
duplicate field/enum-value/message/enum/service/rpc/file options
(repeated parenthesized custom options are legal), duplicate imports,
defaults in proto3, of the wrong type, or out of range for the scalar
type (integer ranges per type; `float`/`double` defaults must be finite
unless written `inf`/`-inf`/`nan`, and a `float` default must not
overflow float32), proto3 enums whose first value is not zero, duplicate
enum numbers without `allow_alias`, and rpc/field references to the
wrong kind. Unknown or misplaced bare options fail validation in every
context (file, message, field, oneof, enum, enum value, service, rpc,
extensions range): a typo like `[packde = true]`, an unknown
`[foo = 1]`, an invalid standard-option value (`jstype = JS_BOGUS`,
`ctype`/`retention`/`idempotency_level = BOGUS`, `deprecated = "yes"`),
and a standard option on the wrong field kind (`jstype` off the 64-bit
integer types, `ctype` off string/bytes, `lazy`/`unverified_lazy`/
`weak` off message-typed fields; an unresolved, possibly imported type
is not provably non-message and is not flagged for lazy/weak) are
`INVALID_OPTION_VALUE` findings, matching protoc; custom options must
be parenthesized and are parsed for syntax only. Reserved names that
are not valid identifiers (`reserved "foo bar"`, `"123abc"`, `""` in a
message or an enum) are `INVALID_RESERVED_NAME`. A generated map-entry
type name (CamelCase field name + `Entry`, so `AttrsEntry` for
`map<...> attrs` and `MyAttrsEntry` for `my_attrs`) colliding with an
explicit nested type, a field, a oneof, a nested enum value, or another
generated entry in the same message is `MAP_ENTRY_NAME_COLLISION`. A
proto2 `extensions` range may span the protobuf-reserved 19000-19999
band (`extensions 1000 to max;` is valid; those numbers are simply
unusable as extension field numbers); empty/out-of-bounds ranges and
overlaps with live fields, reserved ranges, or other extensions ranges
still fail.

Standard options are compared old -> new and are never a clean PASS.
`message_set_wire_format` and `map_entry` changes (added, removed, or
flipped) are breaking; field `ctype`, `lazy`, `unverified_lazy`,
`weak`, `debug_redact`, and `retention`, message
`no_standard_descriptor_accessor`, message/enum
`deprecated_legacy_json_field_conflicts`, enum-value `debug_redact`,
rpc `idempotency_level`, and extensions-range `verification` changes
warn — verification is compared over the overlap of the old and new
extensions ranges, so splitting, merging, or resizing a range cannot
hide a `DECLARATION`/`UNVERIFIED` flip on numbers present on both
sides (one finding per maximal changed region, subject naming that
region; non-overlapping added/removed parts keep their existing
behavior) — all as `OPTION_CHANGED`, which is
catalogued breaking (like `FILE_OPTION_CHANGED`) so policy cannot
disable or downgrade it, while individual findings remain waivable by
exact subject (for example `p.M.a.option_ctype`). Field `jstype`
changes warn as `JSTYPE_CHANGED`. An option written explicitly at its
descriptor default (`jstype = JS_NORMAL`, `ctype = STRING`,
`lazy = false`, `map_entry = false`,
`idempotency_level = IDEMPOTENCY_UNKNOWN`, `retention =
RETENTION_UNKNOWN`, ...) is the same as unset and produces no finding.
Options with dedicated findings keep them: `packed`, `json_name`,
`default`, `deprecated`, and `allow_alias` removal. Enum identity is
by name first: reordering aliases, or declaring a new alias first,
changes the canonical (first-declared) name for that number and warns
as `ENUM_ALIAS_ORDER_CHANGED`, never as a rename. Removing an alias
name while the number lives on under a surviving alias stays breaking
(`ENUM_VALUE_REMOVED` under the default policy) even when the removed
name is reserved, because a full reservation would also require
reserving the number, which would overlap the surviving alias
(`ENUM_RESERVED_OVERLAP`); waive it explicitly if the removal is
intended.

Standard file options are compared: namespace/package options
(`java_package`, `java_outer_classname`, `go_package`,
`objc_class_prefix`, `csharp_namespace`, `swift_prefix`,
`php_class_prefix`, `php_namespace`, `php_metadata_namespace`,
`ruby_package`) are breaking when changed, added, or removed; codegen
options (`java_multiple_files`, `java_string_check_utf8`,
`optimize_for`, `cc_enable_arenas`, generic-service flags, file-level
`deprecated`, …) warn. Import `public`/`weak` modifier changes warn
(`IMPORT_MODIFIER_CHANGED`). Deprecated-marking changes on fields, enum
values, messages, enums, services, and rpcs are info findings.

The summary field `check_evaluations` counts evaluation units performed
(one per field/message/enum/rpc/reservation/policy entry examined); it
is not a count of distinct catalog checks, and it is not a denominator
for findings. Honest denominators are the `counts` block (messages,
fields, enums, enum values, services, rpcs per side, messages compared).

## Wire-compatibility matrix

| Group | Types | Within-group change | Crossing |
|---|---|---|---|
| plain varint | `int32 int64 uint32 uint64 bool`, enums | warning (narrowing `int64->int32`, sign change `uint->int`, `bool<->int`, enum<->int changes JSON rendering) | breaking |
| zigzag varint | `sint32 sint64` | warning (narrowing) | breaking, including to/from plain varint: same wire type, different decoded value |
| 32-bit | `fixed32 sfixed32 float` | warning (bit reinterpretation) | breaking |
| 64-bit | `fixed64 sfixed64 double` | warning (bit reinterpretation) | breaking |
| length-delimited | `string bytes`, messages, maps, packed repeated | `string<->bytes` warning (UTF-8/JSON), `message<->bytes` warning, different message/enum type breaking, `message<->string` breaking | breaking |

Cardinality (`repeated` <-> singular) is breaking; toggling `packed` on a
repeated numeric field is a warning (standard parsers accept both).
`map<K,V>` key changes warn within a wire group and break across groups;
value changes follow the matrix above. `map` <-> repeated message is
wire-compatible (warning, JSON/source shape changes) **only** when the
message has the exact map-entry shape: exactly two singular fields,
`key = 1` of the map key type and `value = 2` of the map value type
(exact type match, default json_names, no oneof membership, not
`map_entry = false`, value type resolvable). A repeated non-entry
message — wrong key/value type, extra fields, swapped numbers, wrong
field names, unresolved entry type — is a breaking `MAP_TYPE_CHANGED` in
both directions, as is `map` <-> singular.

## Severities and verdicts

- `breaking` — existing data, JSON consumers, or generated code break.
- `warning` — compatible on the wire but semantics/shape need confirmation.
- `info` — safe evolution (additions, properly reserved removals).

Verdict: `FAIL` if any unwaived breaking finding exists (or any unwaived
warning when policy `fail_on` is `warning`); else `PASS_WITH_WAIVERS` if
any finding was waived; else `PASS_WITH_WARNINGS`; else `PASS`. Exit codes:
0 pass variants, 1 fail, 2 usage/input error.

Categories: `WIRE` (binary compatibility), `JSON` (JSON/text format names),
`SOURCE` (generated code / API surface), `VALIDATION` (self-consistency),
`POLICY` (policy/waiver integrity).

## Hard floors

These checks cannot be disabled, downgraded, or waived; a policy that tries
gets a `POLICY_WEAKENING` failure and the attempt is not applied:
field-number reuse, field-number change, cross-wire-group type change,
message/enum type change, enum value renumbering, reserved-number reuse,
reserved-range removal, duplicate field/enum numbers, invalid field
numbers, policy weakening itself, and invalid waivers. Disabling or
downgrading any check whose **effective severity** under the policy is
breaking is also weakening. Effective severity accounts for policy knobs
(`unresolved_types: "breaking"` makes `UNRESOLVED_TYPE` breaking;
`treat_rename_as` sets rename severity with a warning floor;
`require_reserved_on_removal` sets unreserved-removal severity) and for
escalating severity overrides. So `{"unresolved_types": "breaking",
"disabled_checks": ["UNRESOLVED_TYPE"]}` and an override escalating a
check to `breaking` combined with disabling it both fail with
`POLICY_WEAKENING` instead of passing clean; disabling a check that
effectively runs at warning/info (e.g. renames under
`treat_rename_as: "warning"`) is allowed. Severity overrides may only
escalate relative to effective severity.

## Waivers

Each waiver in the policy JSON requires:

- `check`: exact check id (not a hard floor);
- `subject`: exact subject, e.g. `acme.billing.v1.Invoice.legacy_code`.
  Subjects are unique per finding: reserved findings carry the range/name
  (`…Invoice.reserved_5_to_6`, `…Invoice.reserved_name_legacy_code`),
  validation findings carry the field/value number and the schema side
  (`p.M.a_2.new`, `p.S.Call.request.old`), and one waiver waives exactly
  one finding. Case variants do not match; surrounding whitespace or
  unicode tricks make the waiver invalid rather than matching;
- `reason`: at least 10 characters;
- `approver` and `requester`: different people after folding case,
  separators (`. _ - + @` and spaces), zero-width characters, diacritics
  (`álice` == `alice`, `Renée` == `renee`), and common look-alike
  characters;
- `expires`: strict `YYYY-MM-DD` only (`20270115` and `2027-1-5` are
  invalid), not in the past relative to `--as-of`, and no further out
  than `max_waiver_days` (itself capped at 180). `--as-of` is likewise
  strict.

Waived findings stay in the report marked `[waived]`; the verdict is
`PASS_WITH_WAIVERS`, never clean PASS. A waiver matching nothing is a
`WAIVER_UNUSED` warning; an invalid/expired/self-approved waiver is a
`WAIVER_INVALID` failure.

## Policy validation

Unknown keys, `null` values, wrong types (a boolean is not an integer),
unknown check ids, and duplicate JSON keys are input errors (exit 2), never
silently ignored. Configurable: `fail_on`, `require_reserved_on_removal`
(when false, unreserved removal is a warning instead of breaking),
`treat_rename_as` (`breaking` or `warning`; `info` is weakening and floors
at warning), `unresolved_types` (`warning` or `breaking`),
`max_waiver_days` (≤ 180), `disabled_checks`, `severity_overrides`,
`waivers`.

## Fingerprint

SHA-256 over a canonical JSON form: syntax, package, sorted imports
with their `public`/`weak` modifiers, standard file options, and per
message/enum/service sorted entries including field names, numbers,
labels, explicit-optional, resolved types, effective json_names,
effective packed flags, deprecated flags (field, enum value, message,
enum, service, rpc), canonical defaults, oneof membership, merged
reserved ranges/names, merged extensions ranges with their effective
`verification`, effective standard options (message
`message_set_wire_format`/`map_entry`/
`no_standard_descriptor_accessor`/
`deprecated_legacy_json_field_conflicts`, enum
`deprecated_legacy_json_field_conflicts`, field
`ctype`/`jstype`/`lazy`/`unverified_lazy`/`weak`/`debug_redact`/
`retention`, enum-value `debug_redact`, rpc `idempotency_level`),
enum values with numbers, `allow_alias`, and rpc request/response
types with streaming flags. Enum values are kept in declaration order:
the first value and the canonical alias name per number are semantic,
so reordering enum values or aliases changes the fingerprint.
Reordering fields, types, comments, or whitespace does not change it;
neither do representation-only variants — reserved `2 to 3` vs
`2, 3`, default `1.0` vs `1.00` or `16` vs `0x10` or `010` vs `8`,
explicit `json_name` pinned to the implicit value, explicit
`packed = true` in proto3, or a standard option written explicitly at
its descriptor default. Any semantic change above does change it,
including any effective standard-option or import-modifier change. In masked mode the
fingerprint is salted per run so a masked report cannot be used to
confirm a candidate schema.

## Masked mode

`--masked` replaces every user identifier — package and its components,
message/enum/service/rpc names, field names, effective and explicit
json_names, enum value names, oneof names, reserved names, import paths,
file paths, file-option values, unknown/custom option names, generated
map-entry names, waiver subjects/people/reasons, and
**referenced-but-undefined type names** (field, map-value, and rpc types
as written and as resolved guesses, e.g. inside `MESSAGE_TYPE_CHANGED`
details) — with consistent salted-hash pseudonyms (`id_<12 hex>`),
including inside finding messages, subjects (the identifier span inside
`reserved_name_<name>` / `<field>_<number>` subjects is masked), and the
remediation plan. Masking is a single token pass over the output, so its
cost does not grow with the number of identifiers collected. Structural
values (check ids, severities, categories, verdict) remain. Input errors
in masked mode print a generic message, and argument-parsing errors
never echo user-supplied values when `--masked` is present, so no
identifier leaks through an error path.

## Limitations (honest)

- **Imports are not resolved.** Import paths are recorded and compared;
  types defined in imported files are checked by name only, with a
  well-known `google.protobuf.*` allowlist. Unresolved references are
  warnings by default (`unresolved_types` can make them breaking), and any
  import presence adds an `IMPORTS_NOT_RESOLVED` info finding.
- **Custom options** are parsed syntactically (including aggregate and
  list values) but not evaluated; they do not affect the fingerprint.
  Standard file/message/enum/enum-value/field/service/rpc/extensions
  options listed above are evaluated, including in the fingerprint.
  The aggregate `declaration` extensions option is parsed for syntax
  only, like a custom option. A map-entry value type that does not resolve in-file cannot
  be proven to match, so `map` <-> repeated message breaks in that case.
- **Editions, groups, and `extend` blocks fail closed** (exit 2) instead of
  being approximated.
- Rename candidates for types/services/rpcs are same-shape heuristics
  reported as warnings alongside the removal finding.
- This is a compatibility gate, not a compiler: run `protoc`/`buf lint`
  and `buf breaking` in CI too where available.

## Check catalog

All 87 checks, in catalog order. Severity is the catalog (maximum) severity; individual findings may run lower where the description says so (for example tuning `OPTION_CHANGED` / `FILE_OPTION_CHANGED` instances warn).

| Check | Severity | Category | Hard floor | Meaning |
|---|---|---|---|---|
| `SYNTAX_CHANGED` | breaking | SOURCE | no | syntax changed between proto2 and proto3 |
| `SYNTAX_MISSING` | warning | SOURCE | no | no syntax declaration; proto2 assumed |
| `PACKAGE_CHANGED` | breaking | SOURCE | no | package renamed, added, or removed (breaks generated code and google.protobuf.Any type URLs) |
| `MESSAGE_REMOVED` | breaking | SOURCE | no | message removed |
| `ENUM_REMOVED` | breaking | SOURCE | no | enum removed |
| `SERVICE_REMOVED` | breaking | SOURCE | no | service removed |
| `MESSAGE_ADDED` | info | SOURCE | no | message added |
| `ENUM_ADDED` | info | SOURCE | no | enum added |
| `SERVICE_ADDED` | info | SOURCE | no | service added |
| `TYPE_KIND_CHANGED` | breaking | WIRE | no | type changed kind (message <-> enum) |
| `TYPE_RENAME_CANDIDATE` | warning | SOURCE | no | a removed type and an added type have the same shape; likely a rename |
| `FIELD_REMOVED_UNRESERVED` | breaking | WIRE | no | field removed without reserving both its number and name |
| `FIELD_REMOVED_RESERVED` | info | WIRE | no | field removed with number and name reserved |
| `FIELD_ADDED` | info | WIRE | no | field added |
| `REQUIRED_FIELD_ADDED` | breaking | WIRE | no | new required field; old writers will not set it |
| `FIELD_RENAMED` | breaking | JSON | no | field renamed (JSON name and generated accessors change) |
| `FIELD_NUMBER_CHANGED` | breaking | WIRE | yes | field kept its name but changed number |
| `FIELD_NUMBER_REUSED` | breaking | WIRE | yes | field number reused by a different field/type |
| `RESERVED_NUMBER_REUSED` | breaking | WIRE | yes | new field uses a number reserved in the old schema |
| `RESERVED_NAME_REUSED` | breaking | JSON | no | new field uses a name reserved in the old schema |
| `RESERVED_RANGE_REMOVED` | breaking | WIRE | yes | a reserved range from the old schema is no longer reserved, enabling reuse |
| `RESERVED_NAME_REMOVED` | breaking | JSON | no | a reserved name from the old schema is no longer reserved |
| `TYPE_CHANGED_WIRE_INCOMPATIBLE` | breaking | WIRE | yes | field type changed across wire groups (or plain varint <-> zigzag) |
| `TYPE_CHANGED_WIRE_COMPATIBLE` | warning | WIRE | no | field type changed within a wire group; values may narrow or reinterpret |
| `MESSAGE_TYPE_CHANGED` | breaking | WIRE | yes | message-typed field changed to a different message type |
| `ENUM_TYPE_CHANGED` | breaking | WIRE | yes | enum-typed field changed to a different enum type |
| `CARDINALITY_CHANGED` | breaking | WIRE | no | repeated <-> singular cardinality change |
| `MAP_TYPE_CHANGED` | breaking | WIRE | no | map key/value type changed incompatibly |
| `MAP_ENTRY_CARDINALITY` | warning | WIRE | no | map <-> repeated entry message; wire compatible but source/JSON shape changes |
| `PACKED_CHANGED` | warning | WIRE | no | packed encoding toggled on a repeated numeric field |
| `LABEL_REQUIRED_ADDED` | breaking | WIRE | no | field became required; old writers may omit it |
| `LABEL_REQUIRED_REMOVED` | info | WIRE | no | required field became optional |
| `PRESENCE_CHANGED` | warning | WIRE | no | explicit presence (proto3 optional) added or removed |
| `JSON_NAME_CHANGED` | breaking | JSON | no | effective json_name changed |
| `FIELD_ONEOF_CHANGED` | breaking | WIRE | no | field moved into, out of, or between oneofs |
| `ONEOF_REMOVED` | breaking | SOURCE | no | oneof removed while its fields remain |
| `ONEOF_ADDED` | info | SOURCE | no | oneof added |
| `DEFAULT_CHANGED` | warning | SOURCE | no | proto2 default value changed |
| `DEPRECATED_CHANGED` | info | SOURCE | no | deprecated marking changed |
| `ENUM_VALUE_REMOVED` | breaking | JSON | no | enum value removed without reserving number and name |
| `ENUM_VALUE_REMOVED_RESERVED` | info | JSON | no | enum value removed with number and name reserved |
| `ENUM_VALUE_ADDED` | info | JSON | no | enum value added |
| `ENUM_VALUE_RENAMED` | breaking | JSON | no | enum value renamed (JSON/text format uses the name) |
| `ENUM_VALUE_NUMBER_CHANGED` | breaking | WIRE | yes | enum value kept its name but changed number |
| `ENUM_RESERVED_REMOVED` | breaking | WIRE | no | enum reserved range/name removed, enabling reuse |
| `ENUM_RESERVED_REUSED` | breaking | WIRE | no | new enum value uses a number/name reserved in the old schema |
| `ALLOW_ALIAS_REMOVED` | warning | SOURCE | no | allow_alias removed from enum |
| `ENUM_ALIAS_ORDER_CHANGED` | warning | SOURCE | no | the first-declared (canonical) name for an enum number changed because aliases were reordered or a new alias was declared first; JSON/text rendering may use the other name |
| `OPTION_CHANGED` | breaking | SOURCE | no | standard option changed; message_set_wire_format and map_entry changes are breaking, other standard options (field ctype/lazy/unverified_lazy/weak/debug_redact/retention, message/enum codegen options, enum-value debug_redact, rpc idempotency_level, extensions verification) warn |
| `JSTYPE_CHANGED` | warning | JSON | no | field jstype changed; JavaScript JSON representation of 64-bit integers changes (number vs string) |
| `RPC_REMOVED` | breaking | SOURCE | no | rpc removed |
| `RPC_ADDED` | info | SOURCE | no | rpc added |
| `RPC_RENAME_CANDIDATE` | warning | SOURCE | no | removed and added rpc have the same signature; likely a rename |
| `RPC_TYPE_CHANGED` | breaking | WIRE | no | rpc request/response type changed |
| `RPC_STREAMING_CHANGED` | breaking | WIRE | no | rpc streaming flag changed |
| `IMPORT_REMOVED` | warning | SOURCE | no | import removed |
| `IMPORT_MODIFIER_CHANGED` | warning | SOURCE | no | import public/weak modifier changed (transitive visibility of imported types changes) |
| `FILE_OPTION_CHANGED` | breaking | SOURCE | no | standard file option changed (generated-code namespace/package or codegen behaviour); namespace options are breaking, tuning options warn |
| `IMPORTS_NOT_RESOLVED` | info | SOURCE | no | imports are recorded but not resolved; types from imports are checked by name only |
| `EXTENSIONS_RANGE_REMOVED` | warning | WIRE | no | proto2 extensions range removed or shrunk |
| `EXTENSIONS_NOT_ALLOWED` | breaking | VALIDATION | no | extensions declaration in proto3 (extensions ranges are proto2 only) |
| `DUPLICATE_IMPORT` | breaking | VALIDATION | no | same import path declared more than once |
| `DUPLICATE_TYPE` | breaking | VALIDATION | no | duplicate type definition |
| `DUPLICATE_FIELD_NUMBER` | breaking | VALIDATION | yes | two fields share a number in one message |
| `DUPLICATE_FIELD_NAME` | breaking | VALIDATION | no | two fields share a name in one message |
| `DUPLICATE_JSON_NAME` | breaking | JSON | no | two fields share an effective json_name |
| `INVALID_FIELD_NUMBER` | breaking | VALIDATION | yes | field number <= 0, > 536870911, or in the protobuf-reserved 19000-19999 range |
| `RESERVED_OVERLAP` | breaking | VALIDATION | no | reserved range/name overlaps a live field or another reservation |
| `INVALID_RESERVED_RANGE` | breaking | VALIDATION | no | reserved range is empty or out of bounds |
| `INVALID_MAP_KEY` | breaking | VALIDATION | no | map key type is not an integral, bool, or string type |
| `INVALID_LABEL` | breaking | VALIDATION | no | label invalid here (required in proto3, label/map/repeated inside oneof, repeated/required map) |
| `INVALID_OPTION_VALUE` | breaking | VALIDATION | no | option invalid here: unknown or misplaced bare option, invalid option value, option on the wrong field type, default in proto3, packed on non-packable/non-repeated, default type mismatch, or duplicate option |
| `INVALID_EXTENSIONS_RANGE` | breaking | VALIDATION | no | extensions range is empty or out of bounds (1..536870911); a range may span the protobuf-reserved 19000-19999 band, whose numbers are simply unusable |
| `EXTENSIONS_OVERLAP` | breaking | VALIDATION | no | extensions range overlaps a live field, a reserved range, or another extensions range |
| `INVALID_MAP_ENTRY` | breaking | VALIDATION | no | map_entry = true message does not have the exact map-entry shape (singular key = 1 with a valid map key type, singular value = 2, nothing else) |
| `INVALID_RESERVED_NAME` | breaking | VALIDATION | no | reserved name is not a valid identifier |
| `MAP_ENTRY_NAME_COLLISION` | breaking | VALIDATION | no | generated map-entry type name (CamelCase field name + Entry) collides with an explicit nested type, field, oneof, or another generated map entry in the same message |
| `ENUM_FIRST_VALUE_NONZERO` | breaking | VALIDATION | no | first enum value is not zero in proto3 |
| `DUPLICATE_ENUM_VALUE_NUMBER` | breaking | VALIDATION | yes | duplicate enum value number without allow_alias |
| `DUPLICATE_ENUM_VALUE_NAME` | breaking | VALIDATION | no | duplicate enum value name |
| `ENUM_RESERVED_OVERLAP` | breaking | VALIDATION | no | enum reservation overlaps a live value |
| `EMPTY_ENUM` | breaking | VALIDATION | no | enum has no values |
| `UNRESOLVED_TYPE` | warning | VALIDATION | no | type reference does not resolve inside this file or the well-known list |
| `TYPE_KIND_MISMATCH` | breaking | VALIDATION | no | reference resolves to the wrong kind (e.g. rpc type is an enum, field type is a service) |
| `POLICY_WEAKENING` | breaking | POLICY | yes | policy attempts to disable/downgrade a hard-floor check or exceed waiver caps |
| `WAIVER_INVALID` | breaking | POLICY | yes | waiver is expired, malformed, self-approved, over the day cap, or targets a hard floor |
| `WAIVER_UNUSED` | warning | POLICY | no | waiver matches no finding |
