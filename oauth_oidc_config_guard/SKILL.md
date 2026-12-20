---
name: oauth-oidc-config-guard
description: Audit an OAuth2/OIDC client and authorization-server configuration export offline before it ships — redirect/post-logout URI and web-origin safety (wildcards, http, fragments, userinfo, backslashes, loopback-in-production, private IPs, custom schemes, duplicates, cross-client sharing), grant and response-type rules (implicit and password grants, client_credentials misuse, hybrid front-channel tokens), PKCE enforcement (public clients, plain method, server S256 support), client authentication and secret age/entropy, refresh-token rotation and reuse detection, access/refresh/ID-token and authorization-code lifetimes, broad and unknown scopes, third-party consent, wildcard audiences, issuer/TLS and signing-algorithm checks (none, symmetric HS with multiple/public clients), policy hard floors the export cannot weaken, audited expiring waivers, and a masked shareable report. Metadata only — secret values are rejected — read-only, no API keys, no network.
version: 1.2.1
---

# OAuth2 / OIDC Configuration Guard

Use this skill when an identity provider (Auth0, Okta, Keycloak, Entra ID,
Cognito, a home-grown authorization server, …) exports its client registry
and server settings, and the team needs an honest gate before that
configuration reaches production: which redirect URIs would let an attacker
steal authorization codes, which legacy grants are still switched on, which
public clients skip PKCE, which secrets have not rotated in a year, and
which tokens live long enough to be worth stealing. Provider consoles show
one client at a time; the dangerous combinations live across the registry.
This skill audits one JSON export, offline and read-only. It never connects
to an identity provider, never sees a secret value, and never writes a file.

## The hard gate: what is never done

- **No verdict on a malformed export.** `check` exit `0` is PASS, `2` is
  PASS_WITH_WARNINGS (including any waived finding — never a clean PASS),
  `3` is FAIL, `1` means the gate itself failed: duplicate JSON keys,
  unknown keys at any level, `null` for an optional field (omit the key
  instead), wrong types (booleans/floats/strings as lifetimes), unknown
  grant/response/auth/PKCE/signing values, duplicate client ids, duplicate
  entries in grant/scope/response lists, email-shaped or spaced ids, and
  hostile JSON (oversized, extreme nesting, lone surrogates) as a clean
  input error with no traceback. **Secret values are rejected**: any key named like
  `client_secret`, `password`, `private_key`, `api_key`, or `secret`
  anywhere in the export is an input error — export metadata (age, entropy)
  only. Ids must be opaque (`web-app`, `billing-service`); the format check
  cannot detect a name-shaped token, so the exporter must use genuinely
  opaque ids.
- **Redirect URIs are exact or they are findings.** Wildcards anywhere in a
  redirect/post-logout URI are a non-waivable FAIL. Plain http in
  production, fragments, userinfo, backslashes (parser confusion),
  unspecified hosts (`0.0.0.0`), private/non-global IPs in production, and
  non-http(s) schemes for non-native clients all FAIL. Loopback http is
  allowed only for native apps (RFC 8252) or outside production; a web/SPA
  client pointing at localhost in production FAILs. Custom schemes are a
  warning for native apps (prefer claimed HTTPS app links) and a FAIL
  elsewhere. Query strings, public IP literals, and non-ASCII hosts warn.
  Alternate numeric IP encodings browsers resolve (`2130706433`,
  `0x7f000001`, `0177.0.0.1`, `127.1`) are decoded and classified as the
  addresses they mean, with a warning for the non-canonical form;
  whitespace, percent-encoded hosts, and port 0 FAIL, underscore hosts
  warn. Loopback rules apply whatever the scheme — `https://localhost`
  in production FAILs for web/SPA clients just like http. Duplicates
  after scheme/host/default-port normalization warn, and the
  same redirect URI registered on multiple clients warns (code/token
  confusion). Web origins must be bare `scheme://host[:port]` — wildcards,
  paths, queries, and http in production FAIL. A code-grant client with no
  redirect URI FAILs; registered-but-unused redirect URIs warn.
- **Legacy grants fail.** Implicit flow (grant or pure `token`/`id_token`
  response types) and the resource-owner password grant are FAILs; hybrid
  response types returning front-channel tokens warn.
  `client_credentials` on a public client, or with user scopes
  (`openid`/`profile`/`email`/`offline_access`…), FAILs, as do the
  token-exchange and JWT-bearer grants on a public client. A public
  client claiming `private_key_jwt`/mTLS authentication FAILs (SPA/web)
  or warns (native) — a key on an end-user device is not a credential.
  Undeclared `response_types` on a code client warn as unverifiable. Response types
  and grants that contradict each other are flagged. Application type must
  match client type: an SPA declared confidential FAILs (a browser cannot
  keep a secret), a public service client FAILs, a confidential native app
  warns.
- **PKCE is enforced where it matters.** A public client using
  authorization code without required PKCE FAILs; the `plain` method FAILs
  even alongside S256; a server that does not support S256 while code
  clients exist FAILs (and still accepting `plain` warns). Confidential
  clients without required PKCE warn, or FAIL when policy
  `require_pkce_for_confidential` is set. Required-but-undeclared methods
  warn as unverifiable rather than passing silently.
- **Client authentication and secrets are audited.** A public client using
  a shared-secret auth method FAILs; a confidential client with
  `token_endpoint_auth_method: none` FAILs; `client_secret_post` warns.
  Secret age beyond policy (default 365 days) FAILs, past 75% of policy
  warns rotation-due-soon; entropy below policy (default 128 bits) FAILs;
  undeclared age/entropy warn — never assumed compliant.
- **Tokens must not outlive their welcome.** Access-token lifetime over
  policy (default 3600s) FAILs, over 900s warns; refresh-token lifetime
  over policy (default 30 days) FAILs; authorization-code lifetime over
  policy (default 600s) FAILs, over 300s warns; ID-token lifetime over
  policy (default 3600s) FAILs. Undeclared lifetimes warn with the
  denominator visible in the summary. Refresh tokens without rotation or
  reuse detection FAIL for public clients and warn for confidential ones.
- **Scopes, consent, and audiences are least-privilege.** Scope checks
  are case-insensitive and pattern-based: broad scopes (`admin`,
  `ADMIN`, `admin:write`, `api.admin`, `admin*`, `root:access`,
  `superuser:access`, `administrators`, `delete:all`, `*`, `full.access`,
  any wildcard or `:all` form except read-all) FAIL; read-all
  (`all:read`), administrative-read (`admin:read`), scoped destructive
  (`delete:own`), and broad write/manage scopes warn; scopes the server does not list as supported
  warn, and undeclared `supported_scopes`/`supported_grant_types` warn
  rather than silently disabling those checks; `offline_access` without
  the refresh grant warns; a third-party client holding sensitive or
  write/delete/admin/edit/create/update/destroy scopes without required
  consent FAILs; any `*` in an audience FAILs. Dormant dangerous
  settings warn instead of passing silently: refresh/ID-token/code
  lifetimes or secret metadata declared for features the client does
  not use.
- **The server itself is checked.** A non-HTTPS issuer FAILs and can never
  be waived (http loopback outside production only warns); issuer query/
  fragment/userinfo, wildcard, loopback, private-IP, and malformed
  numeric-IP hosts FAIL; undeclared/empty access-token signing algorithms
  warn; `tls_required: false` FAILs, undeclared warns.
  Signing algorithms including `none` are a non-waivable FAIL; symmetric
  HS* signing FAILs when multiple or public clients exist (any secret
  holder can forge tokens) and warns for a single confidential client.
  Legacy grants still supported server-wide warn even if no client uses
  them yet.
- **Policy has hard floors.** The export may tighten but never weaken past
  built-in limits: access-token max cap 3600s, refresh max cap 90 days,
  code max cap 600s, ID-token max cap 86400s, secret-age max cap 365 days,
  secret-entropy floor 80 bits, and `allow_localhost_redirect_in_production`
  can never be enabled. Weakening is a non-waivable `policy-weakening`
  FAIL and the value is clamped, so the stricter limit still applies to
  the audit. Access max above refresh max is `policy-incoherent`.
- **Disabled clients are counted, not audited; empty is never PASS.** A
  disabled client's configuration cannot be exploited, so its checks are
  skipped and it appears in the denominators. An export with no clients, or
  none enabled, warns — never a clean PASS.
- **Waivers are audited, expiring, and bounded.** A waiver names a finding
  code and the exact subject (`client-id`, or `client-id/redirect-uris`,
  `client-id/post-logout-redirect-uris`, `client-id/web-origins`,
  `authorization_server`, `policy`), a requester and a *different* approver
  (case/separator normalization applies, so `dev-1` vs `Dev_1` is still
  self-approval), a reason code from a fixed enum (no free text), and an
  expiry after `as_of` and within 180 days. Expired, over-long,
  self-approved, unused, or non-waivable-target waivers are not applied
  and are themselves warnings. Non-waivable codes: `policy-weakening`,
  `policy-incoherent`, `wildcard-redirect-uri`, `issuer-not-https`,
  `signing-alg-none`, and the waiver-integrity codes. Waived findings stay
  listed; the verdict is never clean PASS when a waiver was applied.
- **Shareable reports are masked.** `--masked` replaces every component of
  every user-derived subject with salted SHA-256 pseudonyms (salt from
  `--salt` or `OAUTH_GUARD_SALT`, never stored; unsalted masking is
  refused) — including a client id that collides with the synthetic labels
  `policy`/`authorization_server`/`export`, which pass through only when
  structurally synthetic. Finding messages become their code, waiver labels
  are masked, and input/usage errors are scrubbed to a generic line.
  `--masked` on `validate`/`fingerprint` is an error, never ignored.

## Input schema (summary)

```json
{
  "schema_version": 1,
  "as_of": "2026-12-20",
  "environment": "production",
  "authorization_server": {
    "issuer": "https://auth.example.com",
    "id_token_signing_algorithms": ["RS256"],
    "supported_grant_types": ["authorization_code", "refresh_token"],
    "pkce_methods_supported": ["S256"],
    "supported_scopes": ["openid", "profile", "offline_access"],
    "tls_required": true
  },
  "clients": [{
    "id": "web-app", "client_type": "confidential", "application_type": "web",
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "redirect_uris": ["https://app.example.com/oauth/callback"],
    "scopes": ["openid", "profile", "offline_access"],
    "audiences": ["https://api.example.com"],
    "token_endpoint_auth_method": "private_key_jwt",
    "pkce_required": true, "pkce_methods": ["S256"],
    "first_party": true, "require_consent": true,
    "access_token_lifetime_seconds": 900,
    "refresh_token_lifetime_seconds": 2592000,
    "refresh_token_rotation": true, "refresh_token_reuse_detection": true,
    "id_token_lifetime_seconds": 3600,
    "authorization_code_lifetime_seconds": 300
  }],
  "policy": {"require_pkce_for_confidential": true},
  "waivers": []
}
```

Full rules, finding codes, severities, policy defaults/hard limits, and
edge cases: `docs/protocol.md`. A ready template that passes cleanly is in
`templates/oauth-export-template.json`; CI wiring in
`templates/ci-workflow.yml`.

## Commands

```bash
python3 scripts/oauth_guard.py check    oauth-export.json          # gate + full report
python3 scripts/oauth_guard.py check    --json oauth-export.json   # deterministic JSON
python3 scripts/oauth_guard.py report   oauth-export.json          # report, exit 0 unless input error
python3 scripts/oauth_guard.py validate oauth-export.json          # schema only
python3 scripts/oauth_guard.py validate-template oauth-export.json # schema only (alias)
python3 scripts/oauth_guard.py fingerprint oauth-export.json       # canonical SHA-256 for CI
python3 scripts/oauth_guard.py check --masked oauth-export.json    # salt via OAUTH_GUARD_SALT
```

Exit codes: `check` → 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL, 1 input error
(including CLI usage errors — never 2). `report`/`validate`/
`validate-template`/`fingerprint` → 0 on success, 1 on input error; the
report always carries the verdict even though its exit code does not
encode it. Stdout only; the tool never writes files, never touches the
network, and needs no API keys (stdlib only, Python 3.10+).

## Worked examples

`examples/oauth-healthy.json` → PASS: 3 enabled clients (confidential web
app with private_key_jwt + PKCE, public native app with PKCE and rotating
refresh tokens, machine client with a 30-day-old 256-bit secret), 2
redirect URIs, 1 post-logout URI, 1 web origin, 5 grants, 6 scopes checked,
0 findings.

`examples/oauth-unhealthy.json` → FAIL: 44 findings (32 unwaived FAIL, 12
warnings) — wildcard and http+fragment redirect URIs, wildcard web origin,
implicit + password grants, public client without PKCE and with `plain`,
shared-secret auth on a public client, 900-day-old 40-bit secret, admin
scope, third-party consent off, 24-hour access/ID tokens, 1-year refresh
tokens without rotation or reuse detection, http issuer, `none` + HS256
signing with public clients present, TLS not required, policy weakening
clamped, and a waiver against the wildcard redirect correctly refused.
Full walkthrough: `examples/walkthrough.md`.

## Limits (documented, not hidden)

Input ≤ 5 MB, ≤ 2,000 clients, ≤ 100 URIs per list per client, lifetimes
bounded per field, dates 2000–2100. JSON only — convert YAML provider
exports first. The tool audits one export snapshot; it cannot see clients,
grants, or settings the export omits, cannot verify that a declared
`pkce_required`/rotation flag is actually enforced by the provider, and
does not judge whether a scope set is commercially appropriate — only
whether the configuration is internally consistent and inside policy.
Undeclared optional fields warn as unverifiable rather than passing. The
fingerprint canonicalizes order-insensitive collections (clients, grants,
scopes, URIs, algorithms, waivers) so reordered exports fingerprint equal.
