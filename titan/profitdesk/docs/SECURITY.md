# ProfitDesk - Security

## Scope

ProfitDesk is a local, single-operator tool. It makes no network
calls, collects no personal data, and stores only product economics
the operator typed in. The only listening socket is the optional web
UI, bound to 127.0.0.1 by default.

## Web UI protections

- A token of at least 16 characters is mandatory; the server refuses
  to start without one. It is read from the `PROFITDESK_TOKEN`
  environment variable only - never a CLI argument (shell history,
  process listings) and never a URL.
- Authentication is a Bearer header or a session cookie issued by
  the login form. Token comparison uses `hmac.compare_digest`.
- Sessions are random, expire after 12 hours, are capped in number,
  and the cookie is `HttpOnly; SameSite=Strict` (plus `Secure` with
  `--secure-cookies` behind a TLS proxy).
- Every POST requires a CSRF token: an HMAC under a random
  per-server secret (not the auth token) of the session id.
- The `Host` header must be on an allowlist (loopback by default),
  which blocks DNS-rebinding attacks. Binding a wildcard address
  does not widen the allowlist; use `--allowed-host` explicitly.
- Failed logins are throttled per client IP. Handler threads are
  capped; excess connections get HTTP 503.
- Request bodies are capped at 256 KiB; only GET/POST are accepted
  (other methods get 405). All user data is HTML-escaped.
- Responses carry a restrictive CSP (`default-src 'none'`, inline
  style only, no scripts), `nosniff`, frame-deny, no-referrer and
  no-store headers. Error pages show plain messages, no tracebacks.
- Request logging is disabled, so tokens and product data never
  reach a log file. The token never appears in any page.

## Data safety

- CSV import validates every row before writing and applies in one
  transaction; a bad file changes nothing.
- Demo seeding refuses to overwrite an existing catalogue without an
  explicit `--replace`.
- Money is stored as TEXT decimals; floats are rejected as inputs.

## If you expose it further

Do not expose the built-in server directly to the internet. Put it
behind a TLS-terminating reverse proxy, set `--secure-cookies`, pass
`--allowed-host` for your hostname, and use a long random token.
