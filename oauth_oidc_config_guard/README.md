# OAuth2 / OIDC Configuration Guard

Offline, read-only gate for an OAuth2/OIDC client-registry and
authorization-server configuration export. Catches wildcard/http redirect
URIs, implicit and password grants, missing or `plain` PKCE, stale or weak
client secrets, non-rotating refresh tokens, over-long token lifetimes,
broad scopes, missing third-party consent, wildcard audiences, non-HTTPS
issuers, and `none`/symmetric signing — with policy hard floors the export
cannot weaken, audited expiring waivers, and a masked shareable report.

```bash
python3 scripts/oauth_guard.py check examples/oauth-healthy.json    # PASS, exit 0
python3 scripts/oauth_guard.py check examples/oauth-unhealthy.json  # FAIL, exit 3
python3 -m unittest discover -s tests                               # test suite
```

Stdlib only, Python 3.10+, no network, no API keys, never writes files.
Secret values are rejected at input; export metadata only.
See `SKILL.md` for the gate rules and `docs/protocol.md` for the full
finding-code catalog.
