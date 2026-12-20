# Walkthrough

## Healthy (`oauth-healthy.json`) — PASS, exit 0

3 enabled clients, 2 redirect URIs, 1 post-logout URI, 1 web origin,
5 grants, 6 scopes checked, 0 findings.

- `web-app`: confidential web client, authorization code + refresh,
  `private_key_jwt`, PKCE S256 required (policy also requires it for
  confidential clients), 900s access tokens (exactly at the warn
  threshold, so no warning), 30-day rotating refresh tokens with reuse
  detection, 300s codes.
- `mobile-app`: public native client, PKCE S256, no secret auth
  (`none`), 600s access tokens, 14-day rotating refresh tokens.
- `billing-service`: confidential service client, `client_credentials`
  only, no redirect URIs, least-privilege `orders:read` scope, declared
  audience, secret 30 days old at 256 bits.
- Server: HTTPS issuer, RS256 only, S256 supported, no legacy grants,
  TLS required.

## Unhealthy (`oauth-unhealthy.json`) — FAIL, exit 3

44 findings: 32 unwaived FAIL, 12 warnings. Highlights:

- Redirect surface: `https://*.example.com/callback` (wildcard,
  non-waivable), `http://app.example.com/callback#frag` (http in
  production + fragment), web origin `*`.
- Grants/PKCE: implicit + password grants, public SPA without required
  PKCE and with `plain`, server supports only `plain` PKCE and still
  lists implicit/password as supported.
- Client auth/secrets: public client using `client_secret_post`,
  900-day-old secret (policy max 365), 40-bit entropy (policy min 128),
  public service client using `client_credentials` with user scopes and
  a wildcard audience.
- Tokens/scopes: 86400s access and ID tokens (policy max 3600s),
  365-day refresh tokens without rotation or reuse detection, 3600s
  authorization codes (policy max 600s), `admin` scope, third-party
  sensitive scopes with consent off.
- Server/policy: http issuer, `none` + HS256 signing while public
  clients exist, TLS not required, policy tries to raise the access
  cap to 86400 and allow localhost redirects in production — both
  clamped with non-waivable `policy-weakening` FAILs, so the 7200s and
  86400s lifetimes still fail against the real 3600s cap.
- Undeclared surface warns instead of passing silently:
  `supported_scopes` and access-token signing algorithms are missing.
- The waiver against `wildcard-redirect-uri` is refused
  (`waiver-non-waivable`): exact redirect registration is never waivable.
