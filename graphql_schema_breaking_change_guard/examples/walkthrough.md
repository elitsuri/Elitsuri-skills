# Walkthrough

Real output from this repository (pinned with `--as-of 2026-01-01` so the
date line is reproducible; fingerprints are content hashes and do not
change between runs).

## Safe evolution: PASS (exit 0)

`examples/old-healthy.graphql` -> `examples/new-healthy.graphql` adds a
field and a type, tightens an output type, adds an optional argument,
loosens an input type, adds an optional input field, adds a value to an
input-only enum, and adds a directive location. Every change is safe, so
all nine findings are `info` and the verdict is a clean PASS:

```bash
$ python3 scripts/graphql_guard.py check --as-of 2026-01-01 \
    examples/old-healthy.graphql examples/new-healthy.graphql
VERDICT: PASS (exit 0, as of 2026-01-01)
old: 10 types, 11 output fields, 2 input fields, 4 enum values
new: 11 types, 15 output fields, 3 input fields, 5 enum values
compared: 11 fields, 7 args, 2 input fields, 4 enum values, 2 union members, 1 directive definitions
findings: 9 (0 fail, 0 warn, 9 info; 0 waived)
fingerprint old: 1b8d2eeccd35cefe0b67824003289a35be2c258934ff3b54c1279568d96faed8
fingerprint new: 8c741c725315fc0ec24d21d979c5bfd2575f6570a79efa8907a177cb4b9104f2

[INFO] directive-location-added @tag.ARGUMENT_DEFINITION: directive @tag location ARGUMENT_DEFINITION added (safe)
[INFO] type-added Comment: object type 'Comment' added (safe)
[INFO] field-added Post.comments: field 'Post.comments' added (safe)
[INFO] field-type-tightened Post.title: output type tightened String -> String! (safe: stronger guarantee)
[INFO] arg-added-optional Query.search(locale:): optional argument 'locale' added (safe)
[INFO] enum-value-added SortOrder.NEWEST: enum value 'SortOrder.NEWEST' added to an input-only enum (safe: senders may use it, nobody must handle it)
[INFO] field-added User.email: field 'User.email' added (safe)
[INFO] input-field-type-loosened UserFilter.limit: type loosened Int! -> Int (safe: accepts strictly more)
[INFO] input-field-added-optional UserFilter.since: optional input field 'UserFilter.since' added (safe)
$ echo $?
0
```

Note the direction awareness: `Post.title: String -> String!` (output
tightening) and `UserFilter.limit: Int! -> Int` (input loosening) are both
safe, for opposite reasons. `SortOrder.NEWEST` is info because `SortOrder`
is used only in input positions; had it been returned by a field, the same
addition would warn.

## Breaking evolution: FAIL (exit 3)

`examples/old-breaking.graphql` -> `examples/new-breaking.graphql` breaks
the contract in 23 ways at once (plus 6 warnings): schema roots changed and
removed, types removed, a kind change, a removed field, a loosened output,
a dropped interface, an interface field added, arguments
removed/required-added/tightened, a changed default, enum and union
members removed and added, input fields removed/tightened/required-added,
a directive removed and another narrowed, a `@specifiedBy` change, and a
new deprecation:

```bash
$ python3 scripts/graphql_guard.py check --as-of 2026-01-01 \
    examples/old-breaking.graphql examples/new-breaking.graphql
VERDICT: FAIL (exit 3, as of 2026-01-01)
old: 11 types, 16 output fields, 2 input fields, 3 enum values
new: 11 types, 17 output fields, 3 input fields, 3 enum values
compared: 12 fields, 5 args, 1 input fields, 2 enum values, 1 union members, 1 directive definitions
findings: 33 (23 fail, 6 warn, 4 info; 0 waived)
fingerprint old: c9a4024c5c0e9d5c733bbcaa044d840b5ccbb57872a6f75d50d4d18766a28060
fingerprint new: a5ec709f1d175a371a60bda3964843ee8863c6b95626eb8dbb85b8620a760c45

[FAIL] directive-repeatable-removed @auth: directive @auth is no longer repeatable
    fix: Restore 'repeatable' on the directive.
[FAIL] arg-added-required @auth(level:): required argument 'level: Int!' added; existing queries do not send it
    fix: Make the new argument optional (nullable or give it a default).
[FAIL] arg-default-removed @auth(role:): default "user" removed from a Non-Null input: it just became required for every client
    fix: Restore the default, or make the argument nullable: omitting clients must not become required senders.
[FAIL] arg-type-changed @auth(role:): type changed String -> String! (input position: tightening Non-Null, renaming, or reshaping lists breaks senders)
    fix: Restore a compatible input type (same named type/list shape; Non-Null may only be removed).
[FAIL] directive-location-removed @auth.OBJECT: directive @auth location OBJECT removed
    fix: Restore the removed directive location(s).
[FAIL] directive-removed @legacy: directive @legacy definition removed
    fix: Restore the directive definition.
[FAIL] type-removed Legacy: object type 'Legacy' removed
    fix: Restore the type, or ship a new major schema version.
[FAIL] type-removed Mutation: object type 'Mutation' removed
    fix: Restore the type, or ship a new major schema version.
[FAIL] field-type-changed Query.search: output type changed [User!]! -> [User] (loosening Non-Null, renaming, or reshaping lists breaks clients)
    fix: Restore a compatible output type (same named type/list shape; Non-Null may only be added).
[FAIL] arg-type-changed Query.search(term:): type changed String -> String! (input position: tightening Non-Null, renaming, or reshaping lists breaks senders)
    fix: Restore a compatible input type (same named type/list shape; Non-Null may only be removed).
[FAIL] arg-added-required Query.user(tenant:): required argument 'tenant: ID!' added; existing queries do not send it
    fix: Make the new argument optional (nullable or give it a default).
[FAIL] arg-removed Query.user(verbose:): argument 'verbose' removed; clients may still send it
    fix: Restore the argument; clients may still send it.
[FAIL] enum-value-removed Role.GUEST: enum value 'Role.GUEST' removed
    fix: Restore the enum value.
[FAIL] union-member-removed SearchResult.Post: union member 'Post' removed from 'SearchResult'
    fix: Restore the union member.
[FAIL] type-kind-changed Settings: type 'Settings' changed kind object -> input
    fix: Restore the original kind; a kind change breaks every client of the type.
[FAIL] interface-removed-from-type User.Node: 'User' no longer implements interface 'Node'
    fix: Restore the interface implementation.
[FAIL] field-removed User.email: field 'User.email' removed
    fix: Restore the field (deprecate first, remove in a major version).
[FAIL] field-type-changed User.name: output type changed String! -> String (loosening Non-Null, renaming, or reshaping lists breaks clients)
    fix: Restore a compatible output type (same named type/list shape; Non-Null may only be added).
[FAIL] input-field-type-changed UserFilter.limit: type changed Int -> Int! (input position: tightening Non-Null, renaming, or reshaping lists breaks senders)
    fix: Restore a compatible input type (same named type/list shape; Non-Null may only be removed).
[FAIL] input-field-added-required UserFilter.since: required input field 'UserFilter.since: DateTime!' added; existing payloads do not send it
    fix: Make the new input field optional (nullable or give it a default).
[FAIL] input-field-removed UserFilter.term: input field 'UserFilter.term' removed; clients may still send it
    fix: Restore the input field; clients may still send it.
[FAIL] schema-root-removed schema.mutation: schema root mutation ('Mutation') removed
    fix: Restore the schema root operation type.
[FAIL] schema-root-changed schema.query: schema root query changed 'Query' -> 'RootQuery'
    fix: Restore the original root type for this operation.
[WARN] scalar-specified-by-changed DateTime: @specifiedBy URL changed "https://example.com/datetime-v1" -> "https://example.com/datetime-v2"
[WARN] interface-field-added Node.label: field 'Node.label' added to interface; every implementer (including external/federated ones) must now provide it
    fix: Confirm every implementer (including federated/external ones) provides the new field.
[WARN] arg-default-changed Query.search(limit:): default changed 10 -> 20 (behavior change for omitting clients)
[WARN] enum-value-added Role.SUPERADMIN: enum value 'Role.SUPERADMIN' added (exhaustive clients may not handle it)
    fix: Check clients with exhaustive handling of this enum before shipping.
[WARN] union-member-added SearchResult.Comment: union member 'Comment' added to 'SearchResult' (exhaustive clients may not handle it)
    fix: Check clients with exhaustive handling of this union before shipping.
[WARN] field-deprecated User.role: newly deprecated (reason: "Use roles instead"); clients must migrate before it can be removed
[INFO] type-added Comment: object type 'Comment' added (safe)
[INFO] field-added Post.label: field 'Post.label' added (safe)
[INFO] type-added RootQuery: object type 'RootQuery' added (safe)
[INFO] field-added User.label: field 'User.label' added (safe)
$ echo $?
3
```

## Waiving one finding

A breaking change that is known and accepted can be waived for a bounded
time with an independent approver. Waiving `field-removed` at `User.email`
(and nothing else) leaves the other 22 failures standing, so this example
still FAILs — a waiver never hides findings it does not name exactly, and
even a fully waived report is `PASS_WITH_WARNINGS`, never a clean PASS:

```json
{"as_of": "2026-01-01",
  "waivers": [{"code": "field-removed", "path": "User.email",
               "requester": "api-team", "approver": "platform-lead",
               "reason": "email moved to the account service; no client reads it",
               "expires": "2026-03-01"}]}
```

```bash
python3 scripts/graphql_guard.py check --policy policy.json \
    examples/old-breaking.graphql examples/new-breaking.graphql
```

See `docs/protocol.md` for the full finding catalog, policy hard floors,
and waiver rules.
