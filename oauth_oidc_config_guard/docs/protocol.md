# Protocol — OAuth2 / OIDC Configuration Guard

## Export format

One JSON object: `schema_version` (1), `as_of` (ISO date), `environment`
(`production` | `staging` | `development`), `authorization_server`,
`clients`, optional `policy`, optional `waivers`. Unknown keys at any
level, `null` optional values, duplicate JSON keys, duplicate client ids,
and secret-valued keys (`client_secret`, `password`, `private_key`,
`api_key`, `secret`, …) are input errors (exit 1). Export metadata only.

Client required fields: `id` (opaque), `client_type`
(`confidential`|`public`), `application_type`
(`web`|`spa`|`native`|`service`), `grant_types`, `redirect_uris`,
`scopes`, `token_endpoint_auth_method`. Optional: `enabled` (default
true), `first_party`, `response_types`, `post_logout_redirect_uris`,
`web_origins`, `audiences`, `pkce_required`, `pkce_methods`,
`require_consent`, the four lifetime fields, `refresh_token_rotation`,
`refresh_token_reuse_detection`, `client_secret_age_days`,
`client_secret_entropy_bits`.

Server required: `issuer`, `id_token_signing_algorithms`. Optional:
`access_token_signing_algorithms`, `supported_grant_types`,
`pkce_methods_supported`, `supported_scopes`, `tls_required`.

## Policy defaults and hard limits

| Key | Default | Hard limit (weakening clamped + FAIL) |
|---|---|---|
| `max_access_token_lifetime_seconds` | 3600 | cap 3600 |
| `max_refresh_token_lifetime_seconds` | 2592000 (30d) | cap 7776000 (90d) |
| `max_authorization_code_lifetime_seconds` | 600 | cap 600 |
| `max_id_token_lifetime_seconds` | 3600 | cap 86400 |
| `max_client_secret_age_days` | 365 | cap 365 |
| `min_client_secret_entropy_bits` | 128 | floor 80 |
| `require_pkce_for_confidential` | false | tightening only |
| `allow_localhost_redirect_in_production` | false | true is weakening, clamped |

`max_access_token_lifetime_seconds` above
`max_refresh_token_lifetime_seconds` is `policy-incoherent` (FAIL,
non-waivable). Exactly at a threshold does not exceed it.

## Finding codes

FAIL unless noted WARN. Subjects: client id, `client-id/redirect-uris`,
`client-id/post-logout-redirect-uris`, `client-id/web-origins`,
`authorization_server`, `policy`, `export`.

Redirect/origin surface: `wildcard-redirect-uri` (non-waivable),
`wildcard-web-origin`, `redirect-uri-not-https`, `web-origin-not-https`,
`redirect-uri-fragment`, `uri-userinfo`, `uri-backslash`, `uri-malformed`,
`uri-unsupported-scheme`, `uri-unspecified-host`, `uri-whitespace`,
`uri-encoded-host`, `uri-port-zero`, `uri-numeric-host-malformed`,
`localhost-redirect-in-production`, `uri-private-ip-host` (WARN outside
production), `redirect-uri-missing`, `web-origin-not-origin`;
WARN: `custom-scheme-redirect` (native only, redirect and post-logout),
`uri-http-non-production`, `uri-alt-ip-encoding`, `uri-underscore-host`,
`uri-ip-literal-host`, `uri-non-ascii-host`, `redirect-uri-query`,
`duplicate-uri`, `redirect-uri-shared-across-clients`,
`redirect-uri-unused`, `web-origin-not-declared`.

Grants/types: `implicit-flow`, `password-grant`,
`client-credentials-public-client`, `client-credentials-user-scope`,
`response-type-without-grant`, `grant-requires-confidential-client`
(token-exchange/JWT-bearer on a public client), `public-client-key-auth`
(WARN for native), `spa-confidential-client`,
`service-public-client`; WARN: `hybrid-front-channel-token`,
`grant-without-response-type`, `client-credentials-refresh-token`,
`device-flow-browser-client`, `native-confidential-client`,
`client-grant-not-supported`, `response-types-not-declared`.

PKCE: `pkce-missing-public-client`, `pkce-plain-method`,
`server-pkce-s256-unsupported`, `pkce-not-required-confidential` (WARN,
FAIL under policy); WARN: `pkce-methods-not-declared`,
`pkce-methods-unused`, `server-pkce-not-declared`,
`server-pkce-plain-supported`.

Client auth/secrets: `public-client-secret-auth`,
`confidential-client-no-auth`, `client-secret-stale`,
`secret-entropy-low`; WARN: `client-secret-in-body`, `secret-entropy-below-recommended`,
`secret-age-not-declared`, `secret-entropy-not-declared`,
`secret-rotation-due-soon` (age ≥ 75% of policy max).

Scopes/consent/audience: `broad-scope`, `consent-not-required`,
`wildcard-audience`; WARN: `read-all-scope`, `admin-read-scope`, `destructive-scope`,
`write-scope`, `unknown-scope`, `dormant-refresh-settings`,
`dormant-id-token-lifetime`, `dormant-code-lifetime`,
`dormant-secret-metadata`, `pkce-required-unused`,
`supported-scopes-not-declared`, `supported-grants-not-declared`,
`offline-access-without-refresh`, `audience-http`,
`audience-not-declared`.

Lifetimes/refresh: `access-token-too-long`, `refresh-token-too-long`,
`authorization-code-too-long`, `id-token-too-long`,
`refresh-rotation-missing` and `refresh-reuse-detection-missing` (FAIL
for public clients, WARN for confidential); WARN: `access-token-long`
(>900s), `refresh-token-long` (>30d), `id-token-long` (>3600s),
`authorization-code-long` (>300s),
`refresh-not-longer-than-access`, and the four
`*-lifetime-not-declared` codes.

Server: `issuer-not-https` (non-waivable), `issuer-malformed`,
`issuer-wildcard-host`, `issuer-loopback-host`, `issuer-private-ip-host`
(WARN outside production),
`tls-not-required`, `signing-alg-none` (non-waivable),
`hs-signing-shared-secret`; WARN: `issuer-http-loopback` (non-production
only), `issuer-alt-ip-encoding`, `issuer-ip-literal-host`,
`issuer-underscore-host`,
`tls-requirement-not-declared`, `access-token-signing-not-declared`,
`hs-signing-symmetric`, `server-legacy-grant-supported`.

Gate integrity: `policy-weakening`, `policy-incoherent` (both
non-waivable); WARN: `empty-export`, `no-enabled-clients`,
`waiver-expired`, `waiver-too-long`, `waiver-self-approved`,
`waiver-unused`, `waiver-non-waivable`.

Scope, consent, and user-scope matching is case-insensitive and
pattern-based (`admin*`, `*:all`, `delete:*`, write/manage segments);
`unknown-scope` comparison against `supported_scopes` stays exact.
`as_of` is the audit date: waiver expiry is judged against it, so export
with a current `as_of` for a current verdict.

## Waivers

Exact `code` + `subject_id` match; a subject-level waiver covers every
finding with that code on that subject. Requester ≠ approver after
lower-casing and removing `-_.`. Reason codes: `legacy-migration`,
`vendor-limitation`, `compensating-control`, `planned-removal`,
`risk-accepted`. Expiry must be after `as_of` and within 180 days.
Non-waivable: `policy-weakening`, `policy-incoherent`,
`wildcard-redirect-uri`, `issuer-not-https`, `signing-alg-none`, and all
waiver-integrity codes. Applied waivers keep findings listed and cap the
verdict at PASS_WITH_WARNINGS.

## Masking and fingerprint

`--masked` needs `--salt` or `OAUTH_GUARD_SALT`; unsalted masking is
refused. Every user-derived subject component becomes
`id-<first 12 hex of sha256(salt + NUL + component)>`; messages become
their code; waiver labels are masked; synthetic subjects pass through
only when structurally synthetic. Input/usage errors are scrubbed.
`fingerprint` is SHA-256 over canonical JSON with clients, grants,
scopes, URIs, audiences, algorithms, supported lists, and waivers
sorted, so ordering-only changes fingerprint identically.

## Exit codes

`check`: 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL, 1 input/usage error.
`report`: 0 unless input error (verdict is in the output).
`validate`/`validate-template`/`fingerprint`: 0 success, 1 input error.
`--masked` with validate/fingerprint is an input error.
