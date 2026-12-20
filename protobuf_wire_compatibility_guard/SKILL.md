---
name: protobuf-wire-compatibility-guard
description: Gate a Protocol Buffers schema release offline by comparing OLD vs NEW .proto files (proto2 and proto3) — wire-group type-change matrix (plain varint vs zigzag, fixed32/64, length-delimited), field removal without reserved number and name, field-number reuse, reserved-range removal and reuse, renames with json_name mitigation, oneof moves, map key/value changes, enum value removal/renumbering/alias handling, rpc type and streaming changes, package, syntax, standard file/message/enum/field/rpc option changes (message_set_wire_format and map_entry breaking; jstype, ctype, lazy, weak, debug_redact, retention, and idempotency_level warning) and import-modifier changes — with a real tokenizer/parser that fails closed on editions, groups, and extend blocks, self-consistency validation of both schemas, policy hard floors that cannot be weakened, audited expiring waivers, a canonical fingerprint (enum declaration order preserved), honest denominators, a prioritized remediation plan, and a masked shareable report. Offline, read-only, no API keys, no network.
version: 1.2.1
---

# Protobuf Wire-Compatibility Guard

Use this skill before shipping a new `.proto` schema: given the currently
deployed file (`old.proto`) and the proposed file (`new.proto`), it decides
whether existing writers/readers, JSON consumers, and generated code break.
It parses both files itself (tokenizer + parser, stdlib only), validates
each for self-consistency, then compares them. It never runs `protoc`,
never resolves imports over the network, and never writes a file.

## The hard gate: what is never done

- **No verdict on unparsed input.** Editions (`edition = "2023"`), proto2
  `group`s, and `extend` blocks are **fail-closed input errors** (exit 2),
  as are unterminated strings/comments/braces, mismatched aggregate
  brackets (`{ a: < b: 1 }`), unknown top-level constructs, duplicate
  `syntax`/`package`, a `syntax` declaration that is not the first
  statement, non-ASCII identifiers, invalid UTF-8, files over 5 MB,
  extreme nesting, and number literals over 40 characters — always a
  clean error, never a traceback, never a PASS. A merely out-of-range
  number within that limit (for example a 30-digit field number) is not
  an input error: it parses and fails validation as
  `INVALID_FIELD_NUMBER` (exit 1). A UTF-8 BOM, form-feed whitespace,
  `\U0001F600` escapes, and repeated custom-option lists
  (`[{a: 1}, {b: 2}]`) are accepted; a `package` statement applies to
  the whole file wherever it appears.
- **Both schemas must stand on their own.** Duplicate field
  numbers/names/json_names, a field sharing a name with a oneof or nested
  type, enum values colliding in their enclosing scope (another enum's
  value, a sibling type, a host message's field/oneof), invalid field
  numbers (≤ 0, > 536870911, or the protobuf-reserved 19000–19999),
  reserved overlaps (including enum reserved ranges and duplicate
  reserved names), invalid map keys, `required` in proto3, unlabeled
  fields in proto2, `extensions` in proto3, labels inside oneofs,
  `packed` on non-packable fields, duplicate field/enum-value/file
  options, duplicate imports, defaults in proto3, of the wrong type, or
  out of range for the scalar (`uint32` default `-1`, `float` default
  `1e999`), proto3 enums whose first value is not zero, duplicate enum
  numbers without `allow_alias`, and rpc/field references to the wrong
  kind are findings in either file. So are unknown or misplaced bare
  options in every context (file, message, field, oneof, enum, enum
  value, service, rpc, extensions range — a typo like `[packde = true]`
  fails, matching protoc; custom options must be parenthesized),
  invalid standard-option values (`jstype = JS_BOGUS`,
  `idempotency_level = BOGUS`, `deprecated = "yes"`), standard options
  on the wrong field kind (`jstype` off 64-bit integers, `ctype` off
  string/bytes, `lazy`/`unverified_lazy`/`weak` off message-typed
  fields), reserved names that are not valid identifiers
  (`reserved "foo bar"`, `"123abc"`, `""`), and a generated map-entry
  type name (`AttrsEntry` for `map<...> attrs`) colliding with an
  explicit nested type, field, oneof, or another generated entry. A
  proto2 `extensions` range may span the protobuf-reserved 19000–19999
  band (`extensions 1000 to max;` is valid; those numbers are simply
  unusable).
- **Field numbers are forever.** Reusing a number for a different
  name/type, moving a field to a new number, using a number or name that
  was reserved in the old schema, and dropping a reserved range are
  breaking; several are hard floors no policy or waiver can soften.
  Removing a field is only safe when the new schema reserves **both** its
  number and its name.
- **Wire groups decide type changes.** Plain varint
  (`int32/int64/uint32/uint64/bool`/enum), zigzag (`sint32/sint64` — same
  wire type, different decoded value, so crossing to/from plain varint is
  breaking), 32-bit (`fixed32/sfixed32/float`), 64-bit
  (`fixed64/sfixed64/double`), and length-delimited
  (`string/bytes/message/map/packed`). Within a group is a warning
  (narrowing, sign change, bit reinterpretation, `string`↔`bytes`);
  across groups is a hard-floor break. A message-typed field changing to a
  different message, or an enum-typed field to a different enum, breaks.
- **JSON and source breaks count too.** Field/enum renames, effective
  `json_name` changes, implicit json_name collisions, package renames
  (generated code + `google.protobuf.Any` type URLs), oneof moves,
  `map`↔repeated-entry shape changes (only a repeated message with the
  exact entry shape — singular `key = 1`, `value = 2`, matching key/value
  types — counts as wire-compatible; anything else breaks), rpc
  renames/type/streaming/deprecated changes, enum-value and
  message/enum/service deprecated changes, standard file-option changes
  (`java_package`, `go_package`, `csharp_namespace`, … breaking;
  `java_multiple_files`, `optimize_for`, `cc_enable_arenas`, … warning),
  and import `public`/`weak` modifier changes are reported with WIRE /
  JSON / SOURCE categories. Standard-option changes are never a clean
  PASS: `message_set_wire_format` and `map_entry` changes are breaking
  (`OPTION_CHANGED`, catalogued breaking so it cannot be disabled or
  downgraded by policy, like `FILE_OPTION_CHANGED`); field
  `ctype`/`lazy`/`unverified_lazy`/`weak`/`debug_redact`/`retention`,
  message/enum `deprecated_legacy_json_field_conflicts`,
  `no_standard_descriptor_accessor`, enum-value `debug_redact`, rpc
  `idempotency_level`, and extensions `verification` changes warn
  (`OPTION_CHANGED`; compared over the overlap of old/new ranges, so
  splitting, merging, or resizing a range cannot hide a flip), and
  field `jstype` changes warn as
  `JSTYPE_CHANGED`. An option written explicitly at its descriptor
  default is the same as unset. Reordering enum aliases (or declaring
  a new alias first) changes the canonical JSON/text name and warns
  (`ENUM_ALIAS_ORDER_CHANGED`), never a rename; removing an alias name
  stays breaking even when the name is reserved, because the number
  cannot also be reserved while the surviving alias uses it.
- **Policy cannot weaken hard floors.** Disabling or downgrading a check
  whose *effective* severity is breaking — by default, by a policy knob
  (`unresolved_types: "breaking"`, `treat_rename_as: "breaking"`,
  `require_reserved_on_removal: true`), or by an escalating severity
  override — produces a `POLICY_WEAKENING` failure and is not applied;
  so `{"unresolved_types": "breaking", "disabled_checks":
  ["UNRESOLVED_TYPE"]}` fails instead of passing clean. Raising
  `max_waiver_days` past 180 or treating renames as info is likewise
  weakening. Unknown keys, `null` values, wrong types (including `true`
  where an integer belongs), and duplicate JSON keys are rejected.
- **Waivers are audited and exact.** Subjects are unique per finding
  (reserved ranges/names, the old/new side of validation findings, rpc
  request/response side are part of the subject), and one waiver waives
  exactly one finding. A waiver needs the exact check id and subject
  (case/whitespace/unicode variants do not match), a real reason, an
  approver different from the requester (separator, case, diacritic, and
  look-alike-character variants are folded — `álice` is `alice`), and a
  strict `YYYY-MM-DD` expiry in the future within the day cap
  (`20270115` is invalid). Hard floors cannot be waived. A waived
  finding is still listed and the verdict is `PASS_WITH_WAIVERS`, never a
  clean PASS. Expired or malformed waivers are themselves failures.

## Commands

```bash
python3 scripts/protobuf_guard.py check old.proto new.proto [--policy policy.json] [--format text|json] [--masked] [--as-of YYYY-MM-DD]
python3 scripts/protobuf_guard.py validate schema.proto [--policy policy.json] [--format text|json] [--masked]
python3 scripts/protobuf_guard.py fingerprint schema.proto [--masked]
python3 scripts/protobuf_guard.py explain FIELD_NUMBER_REUSED
```

Exit codes: `0` pass (including `PASS_WITH_WARNINGS` /
`PASS_WITH_WAIVERS`), `1` fail, `2` usage/input error.

The fingerprint is canonical: reordering fields, messages, comments,
or whitespace keeps it, as do representation-only variants (reserved
`2 to 3` vs `2, 3`; default `1.0` vs `1.00` or `16` vs `0x10`;
explicit `json_name` pinned to the implicit value; explicit
`packed = true` in proto3; a standard option written explicitly at its
descriptor default). Enum values stay in declaration order — the first
value and the canonical alias name per number are semantic — so
reordering enum values or aliases changes it. Changing an effective
json_name, label, reservation, oneof membership, enum number, rpc
streaming/deprecated flag, package, syntax, default value, effective
packed flag, any effective standard option (file, message, enum,
enum-value, field, rpc, extensions verification), or import modifier
also changes it. `--masked` pseudonymizes
every user identifier — including referenced-but-undefined type names,
file-option values, package, types, fields, enum values, services, rpcs,
json_names, import/file paths, unknown/custom option names, generated
map-entry names, waiver subjects/people/reasons — with
salted hashes in a single token pass, including in remediation text and
error paths (argument errors never echo user values under `--masked`),
and salts the fingerprint so a candidate schema cannot be confirmed
against a masked report. The summary's `check_evaluations` counts
evaluation units performed (per field/message/enum/rpc/reservation
examined), not distinct catalog checks.

## Honest limits

Imports are recorded but **not resolved**: types from imported files are
checked by name (a `google.protobuf.*` well-known list is allowed), and the
report says so (`IMPORTS_NOT_RESOLVED`). Custom options are parsed for
syntax (including aggregates) but not evaluated. Editions, groups, and
extend blocks fail closed rather than being guessed at. Rename detection
for types/services/rpcs is a same-shape heuristic warning on top of the
removal finding, not proof. Run `protoc`/`buf` in CI as well; this gate is
the offline compatibility decision, not a compiler.

See `docs/protocol.md` for the wire matrix, severity table, and waiver
rules, and `examples/` for a safe evolution (PASS) and a breaking change
(FAIL).
