# QuoteDesk - Security

## Local-first posture

QuoteDesk makes no network calls. Data lives in a single local SQLite
file. The only listener is the optional web UI, started explicitly by
the user, bound to 127.0.0.1 by default.

## Web UI

- A token of at least 16 characters is mandatory (`QUOTEDESK_TOKEN`
  environment variable only, never a CLI argument); the server
  refuses to start without one.
- Auth: `Authorization: Bearer <token>` or a session cookie from
  `POST /login` (token in the form body, never in a URL). Comparison
  uses `hmac.compare_digest`. Sessions rotate on login, are HttpOnly
  and SameSite=Strict, expire after 12 hours, and are capped.
- Every POST requires a CSRF token: an HMAC under a random server
  secret (not the auth token) of the session id.
- Host-header allowlist (loopback by default, `--allowed-host` to
  extend) blocks DNS-rebinding. Binding a wildcard address does not
  widen the allowlist.
- Request bodies capped at 256 KiB; only GET/POST; all user data
  HTML-escaped; error pages show plain messages, no tracebacks;
  CSP `default-src 'none'` (inline style + data: images only),
  nosniff, frame-deny, no-referrer. Request logging is disabled and
  the token never appears in pages, URLs or logs.
- Failed logins are delayed. If the UI is ever exposed beyond a
  trusted network, put it behind a TLS-terminating reverse proxy.

## Data handling

- No personal data ships with the product; demo data is fictional.
- Logo embedding accepts only local raster images up to 2 MB; SVG is
  refused because it can carry script.
- CSV import validates every row through the same domain rules and
  reports per-row errors instead of failing silently.
- Back up the SQLite file like any business document; anyone with
  the file can read the quotes in it.
