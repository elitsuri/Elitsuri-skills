# MenuDesk — Security

## Threat model
MenuDesk is a single-user local tool. The assets are the menu data
(commercially sensitive pricing) in one SQLite file. The main risks
are: another local process/user reading the database, a malicious
website attacking the local web UI (CSRF / DNS rebinding), and the
access token leaking.

## Controls
- **Token required**: the web server refuses to start without
  `MENUDESK_TOKEN` (>= 8 characters) in the environment. The token is
  never accepted as a CLI argument (process listings) and never
  baked into the Docker image.
- **Constant-time compare**: login uses `hmac.compare_digest`.
- **Session cookie**: holds an HMAC of the token (not the token),
  `HttpOnly; SameSite=Strict; Path=/`.
- **CSRF**: every state-changing POST requires a CSRF token derived
  from the server token; missing/invalid tokens get HTTP 400.
- **DNS-rebinding protection**: the `Host` header must be loopback
  (`127.0.0.1`, `localhost`, `::1`) or an explicitly allowed host
  (`--allowed-host`); otherwise HTTP 403.
- **XSS**: all user text is HTML-escaped; responses carry a
  restrictive `Content-Security-Policy`, `X-Content-Type-Options:
  nosniff`, and `Referrer-Policy: no-referrer`.
- **Request size cap**: form bodies over 64 KiB are rejected.
- **Database file** is chmod 0600 where the OS supports it; SQL is
  parameterized everywhere; foreign keys are enforced.
- **No network egress**: the app makes no outbound calls, has no
  telemetry, and stores no personal data. Demo data is fictional.

## Operator guidance
- Generate a token with `menudesk token`; keep it out of shell
  history files where possible (use an env file with tight perms).
- Bind to `127.0.0.1` (default). If you expose the UI through a
  reverse proxy, terminate TLS there, pass `--allowed-host`, and
  treat the token like a password.
- Back up the single `.db` file (or CSV export) like any business
  document.
