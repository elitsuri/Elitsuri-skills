# GraphQL Schema Breaking-Change Guard

Offline, read-only gate that compares an OLD and a NEW GraphQL SDL schema
and reports direction-aware breaking changes before release: output
positions (removing/loosening fields fails, tightening Non-Null is safe)
versus input positions (removing/tightening arguments and input fields
fails, loosening is safe), required additions, default changes,
enum/union exhaustiveness, interface and directive-definition changes,
and schema-root changes — with policy hard floors, audited expiring
waivers (exact per-finding paths), an order-insensitive fingerprint, and
a masked shareable report. Defaults compare under input coercion
(`[Int] = 1` equals `[Int] = [1]`, `Float = 1` equals `Float = 1.0`), and
adding `@oneOf` to an existing input is a breaking change.

```bash
python3 scripts/graphql_guard.py check examples/old-healthy.graphql examples/new-healthy.graphql    # PASS, exit 0
python3 scripts/graphql_guard.py check examples/old-breaking.graphql examples/new-breaking.graphql  # FAIL, exit 3
python3 -m unittest discover -s tests                                                               # test suite
```

Stdlib only, Python 3.10+, no network, no API keys, never writes files.
See `SKILL.md` for the gate rules and `docs/protocol.md` for the full
finding-code catalog.
