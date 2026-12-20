---
name: graphql-schema-breaking-change-guard
description: Gate a GraphQL schema release offline by comparing OLD vs NEW SDL for direction-aware breaking changes — output positions (removing/loosening fields fails, tightening Non-Null is safe) versus input positions (removing/tightening arguments and input fields fails, loosening is safe), required-argument/input-field additions, default-value changes, enum/union exhaustiveness (input-only enum additions are safe), interface implementation loss and interface-field additions, directive definition/location/repeatable changes, schema-root changes, and type-kind changes — with a real SDL parser, self-consistency validation of both schemas, policy hard floors the policy cannot weaken, audited expiring waivers, an order-insensitive canonical fingerprint, honest denominators, and a masked shareable report. Offline, read-only, no API keys, no network.
version: 1.1.1
---

# GraphQL Schema Breaking-Change Guard

Use this skill before shipping a new GraphQL schema: given the currently
deployed SDL (`old.graphql`) and the proposed SDL (`new.graphql`), it decides
whether existing clients break. The heart of the gate is **direction
awareness** — output and input positions have opposite variance, so the same
edit (`String` → `String!`) is safe on a field and breaking on an argument.
This skill parses both schemas itself (tokenizer + parser, stdlib only),
validates each for self-consistency, then compares them. It never connects
to a GraphQL server, never executes operations, and never writes a file.

## The hard gate: what is never done

- **No verdict on a malformed schema.** `check` exit `0` is PASS, `2` is
  PASS_WITH_WARNINGS (including any waived finding — never a clean PASS),
  `3` is FAIL, `1` means the gate itself failed: malformed SDL, duplicate
  type/field/argument/enum-value/union-member/directive definitions,
  unknown referenced types or applied directives, extensions of undefined
  types or with a mismatched kind, empty definitions, reserved `__` names,
  redefined built-in scalars/directives, variables in constant values,
  invalid default values (wrong literal kind, unknown enum value/input
  field, missing required input field, null for Non-Null, out-of-range Int),
  directive applications on disallowed locations or missing required
  arguments, duplicate non-repeatable directive applications, a `schema`
  definition without a `query` root, and hostile
  input (over 5 MB, extreme wrapper/value nesting, lone surrogates,
  invalid UTF-8) — all as a clean input error with no traceback. Unknown
  policy keys, `null` policy values, and wrong policy types are also
  exit `1`. CLI usage errors exit `1`, never `2`.
- **Both schemas must be self-consistent.** Interface implementers must
  declare transitive interfaces and provide every interface field with a
  covariant return type and contravariant (at-least-as-accepting) argument
  types; extra implementer arguments must be optional. Union members must
  be object types. Output fields must not reference input types and
  arguments/input fields must not reference output types. Schema roots
  must be object types. Required (Non-Null, non-list) input-object cycles
  that can never be constructed are rejected, as are `@oneOf` inputs with
  Non-Null or defaulted fields. A schema that does not stand on its own
  gets no comparison verdict.
- **Output position: loosening breaks, tightening is safe.** Removing a
  type or field, renaming a field's named type, reshaping list wrappers,
  or loosening Non-Null → nullable FAILs (clients relied on the
  guarantee). Tightening nullable → Non-Null (including inside lists) and
  adding fields/types are safe (info). Removing an interface from a type
  FAILs; adding one is safe. Adding a field to an *interface* warns
  (external/federated implementers must now provide it) and policy can
  escalate it to FAIL.
- **Input position: tightening breaks, loosening is safe.** Removing an
  argument or input field, adding a *required* one (Non-Null without a
  default), tightening nullable → Non-Null, renaming, or reshaping lists
  FAILs. Loosening Non-Null → nullable and adding optional arguments/input
  fields (nullable, or Non-Null *with* a default) are safe (info).
  Default-value changes warn (behavior change for omitting clients);
  adding a default warns; removing a default warns, and FAILs when the
  input is Non-Null because it just became required. Defaults are compared
  under input coercion, so `[Int] = 1` vs `[Int] = [1]`, `Float = 1` vs
  `Float = 1.0`, and `-0.0` vs `0.0` are the same default (no finding, same
  fingerprint). Adding `@oneOf` to an existing input FAILs
  (`oneof-added` — previously valid multi-field payloads now break);
  removing it is safe info.
- **Exhaustiveness is a warning, not silence.** Removing an enum value or
  union member FAILs. Adding one warns — exhaustive clients may not handle
  it — and policy can escalate either to FAIL. The one exception: a value
  added to an enum used *only* in input positions (in both schemas) is
  safe info, because senders may use it and nobody must handle it. An enum
  used in both positions, or unused, gets the stricter treatment.
- **Directives and roots are part of the contract.** Removing a directive
  definition, removing directive locations, making a directive
  non-repeatable, or adding a required directive argument FAILs (directive
  arguments follow the input rules). Changing or removing a schema root
  (query/mutation/subscription) FAILs and can never be waived; adding a
  root is safe. A type changing kind (object → input, …) FAILs and can
  never be waived. `@specifiedBy` URL changes and custom applied-directive
  changes (e.g. federation `@key`) warn. New deprecations warn; removing a
  deprecation is info, and a reason-only deprecation change is info.
  Removing an already-deprecated element still FAILs
  by default — only with policy `require_deprecation_before_removal: true`
  does removing a deprecated field/argument/input field/enum value drop
  to WARN (the deprecation grace was satisfied); non-deprecated removals
  stay FAIL either way.
- **Policy has hard floors.** `enum_addition_severity`,
  `union_addition_severity`, and `interface_field_addition_severity` may
  be `warn` or `fail`, never below `warn`: setting `info`/`off` is a
  non-waivable `policy-weakening` FAIL and the value is clamped to `warn`
  so the stricter rule still applies. `max_waiver_days` is capped at 180
  the same way.
- **Waivers are audited, expiring, and bounded.** A waiver names a finding
  code and exact path (`User.email`, `Query.search(limit:)`,
  `Role.GUEST`, `SearchResult.Post`, `User.Node`, `User.@key`,
  `@auth.OBJECT`, `schema.query`); every code that can fire more than once
  for one element names the sub-element, so one waiver waives exactly one
  finding. It also names a requester and a
  *different* approver (case/separator normalization applies, so `dev-1`
  vs `Dev_1` is still self-approval), a reason, and an expiry after
  `as_of` within the waiver cap. Expired, over-long, self-approved,
  unused, or non-waivable-target waivers are not applied and are
  themselves warnings; the finding stands. Non-waivable codes:
  `policy-weakening`, `type-kind-changed`, `schema-root-removed`,
  `schema-root-changed`, and the waiver-integrity codes. Waived findings
  stay listed; the verdict is never clean PASS when a waiver was applied.
- **Shareable reports are masked.** `--masked` replaces every identifier
  in finding/waiver paths with salted SHA-256 pseudonyms (salt from
  `--salt` or `GRAPHQL_GUARD_SALT`, never stored; unsalted masking is
  refused), consistently so the same name maps to the same pseudonym
  within a report. Masking is position-aware: a segment stays readable
  only in a truly structural position (`schema.query` on a schema-root
  finding, `policy.<key>` on a policy-weakening finding, a directive
  location, a built-in directive name) — a user type literally named
  `policy`/`schema` or a field named `query` is still pseudonymized.
  Schema/policy fingerprints in a masked report are salted with the same
  salt, so they cannot be used to confirm a candidate schema (equality
  between old/new is preserved). Messages become their code, waiver
  requester/approver/reason are pseudonymized, counts and verdict remain,
  and input errors are scrubbed to a generic line.
- **Denominators are honest.** The summary reports old/new type, field,
  input-field, and enum-value counts plus how many fields, arguments,
  input fields, enum values, union members, and directive definitions
  were actually compared, and findings by severity with the waived count.

## SDL coverage (summary)

Definitions: `type`, `input`, `interface` (including interface-implements-
interface with `&`), `enum`, `union`, `scalar`, `directive` (arguments,
`repeatable`, locations), `schema`, and `extend` for each of those.
Fields with arguments, input fields, defaults of every constant kind
(int/float/string/block string/boolean/enum/null/list/object), directives
on definitions/fields/arguments/input fields/enum values including
`@deprecated(reason:)`, `@specifiedBy`, and `@oneOf`, descriptions,
comments, `\u{...}` variable-length unicode escapes, nested
list/Non-Null wrappers. Built-in scalars
(`String`/`Int`/`Float`/`Boolean`/`ID`) and built-in directives
(`@include`, `@skip`, `@deprecated`, `@specifiedBy`, `@oneOf`) are
predeclared and must not be redefined; introspection types (`__Schema`
etc.) are reserved and rejected. Roots are inferred from
`Query`/`Mutation`/`Subscription` when no `schema` definition exists.
Full rules, finding codes, severities, policy, and edge cases:
`docs/protocol.md`. A ready policy template is in
`templates/policy-template.json`; CI wiring in `templates/ci-workflow.yml`.

## Commands

```bash
python3 scripts/graphql_guard.py check old.graphql new.graphql            # gate + report
python3 scripts/graphql_guard.py check --format json old.graphql new.graphql
python3 scripts/graphql_guard.py check --policy policy.json old.graphql new.graphql
python3 scripts/graphql_guard.py check --masked old.graphql new.graphql   # salt via GRAPHQL_GUARD_SALT
python3 scripts/graphql_guard.py report old.graphql new.graphql           # report, exit 0 unless input error
python3 scripts/graphql_guard.py validate new.graphql                     # parse + self-consistency only
python3 scripts/graphql_guard.py fingerprint new.graphql                  # canonical SHA-256 for CI
python3 scripts/graphql_guard.py template                                 # print a policy template
```

Exit codes: `check` → 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL, 1 input error.
`report`/`validate`/`fingerprint`/`template` → 0 on success, 1 on input
error; the report always carries the verdict even though its exit code does
not encode it. `--as-of YYYY-MM-DD` pins the waiver-expiry date for
reproducible CI runs. Stdout/stderr only; the tool never writes files,
never touches the network, and needs no API keys (stdlib only,
Python 3.10+).

## Worked examples

`examples/old-healthy.graphql` → `examples/new-healthy.graphql` is PASS
(exit 0, 9 info findings): field/type added, output tightened, optional
argument added, input loosened, optional input field added, value added to
an input-only enum, directive location added.

`examples/old-breaking.graphql` → `examples/new-breaking.graphql` is FAIL
(exit 3, 33 findings: 23 fail, 6 warn, 4 info): schema roots changed/
removed, types removed, kind change, field removed, output loosened,
interface dropped, interface field added, argument removed/required-added/
tightened, default changed, enum and union members removed and added,
input fields removed/tightened/required-added, directive removed and
narrowed, `@specifiedBy` changed, new deprecation.
Full walkthrough with real output: `examples/walkthrough.md`.

## Limits (documented, not hidden)

Input ≤ 5 MB per file, ≤ 5,000 types, ≤ 2,000 members per type, type
wrappers nested ≤ 20, default values nested ≤ 32. SDL only — export the
schema from your server/framework first; executable documents (queries,
fragments) are rejected. Unknown applied directives are input errors, so
federation/framework directives must be defined in the SDL (as
`printSchema` does). The gate compares the declared contract: it cannot
see resolver behavior, authorization rules, or clients' actual operation
documents, and it treats a renamed field/type as remove+add (no rename
detection). Descriptions do not affect the verdict or the fingerprint.
The fingerprint canonicalizes order-insensitive collections (definitions,
fields, arguments, enum values, union members, interfaces, locations,
default-object keys) so reordered schemas fingerprint equal, and
fingerprints defaults/applied-directive arguments in coerced form.
