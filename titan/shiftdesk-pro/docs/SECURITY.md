# ShiftDesk Pro — Security

Version 1.0.0. This document describes the threat model, the protections
that are implemented, their limits, and how to operate ShiftDesk Pro
safely. It is deliberately explicit about what is **not** protected.

## 1. Threat model

ShiftDesk Pro is a **local-first, single-operator** application. The assets
are the roster database (employee names, roles, rates, availability, time
off) and the integrity of the schedule. The adversaries considered:

| Threat | Example | Addressed by |
| --- | --- | --- |
| Network attacker reaching the web UI | Port scan finds `:8000`; tries to read/change the roster | Mandatory token auth; loopback bind by default |
| Malicious website in the operator's browser | A page POSTs to `http://127.0.0.1:8000/...` (CSRF) or resolves its domain to 127.0.0.1 (DNS rebinding) | CSRF tokens on every POST; `Host` allowlist; `SameSite=Strict` session cookie |
| Credential guessing / timing | Online token guessing, timing side channel | Token of at least 32 characters enforced at startup; constant-time `hmac.compare_digest` comparison; CSRF tokens keyed by a separate server secret, so they are not an offline oracle for the token |
| Hostile input files | CSV with formula cells, huge rows, malformed integers | Strict CSV validation, caps, formula-injection guard (see §5) |
| Hostile stored text | Employee name containing HTML/Markdown/SQL metacharacters | HTML escaping, Markdown escaping, parameterized SQL |
| Resource exhaustion | Oversized request bodies, wrong methods/content types | 256 KiB body cap, GET/POST only, form content-type check |
| Accidental exposure | Server started without auth "just for a minute"; token in shell history | Refuses to start without a token; token accepted from environment only, never argv or URL |

**Out of scope / trusted:** the operator themselves and anyone with shell
or filesystem access to the machine or database file; a compromised host
OS or browser; physical access. There is no protection against someone who
can read the `.db` file (see §6) — that is the operator's boundary to
defend with OS accounts, disk encryption, and file permissions.

## 2. Web UI authentication

- A **token of at least 32 characters is mandatory**.
  `web.make_server`/`serve` raise without one (or with a shorter one),
  and the CLI refuses to start when `SHIFT_DESK_TOKEN` is unset, blank
  or under 32 characters. There is no unauthenticated mode and no
  default token. Generate one with
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- The token is supplied **only via the `SHIFT_DESK_TOKEN` environment
  variable**. It is never accepted as a CLI argument (shell history,
  process listings) and never travels in a URL (logs, referrers, history).
- Two authentication paths:
  - `Authorization: Bearer <token>` for scripts/API-style access.
  - Browser login: `POST /login` with the token in the form body issues a
    random session id (`secrets.token_urlsafe(32)`) in an `HttpOnly`,
    `SameSite=Strict`, `Path=/` cookie. The session id is **rotated on
    login** (privilege gain) and discarded on logout. Sessions live in
    server memory only (restarting the server logs everyone out), expire
    after **12 hours**, and are capped at **1000** with the oldest
    evicted first, so session state cannot grow without bound.
    Bearer-authenticated requests never mint sessions.
- Token comparison uses `hmac.compare_digest` on UTF-8 bytes
  (constant-time; non-ASCII tokens are safe).
- Unauthenticated GETs redirect to `/login`; unauthenticated POSTs and
  bad Bearer tokens get `401`. Error pages never contain tracebacks or
  internal details.
- **One shared operator token.** There are no per-user accounts, roles, or
  audit trail: anyone with the token is the manager. Treat it like a
  password: long, random, unique to this install, stored in a password
  manager or a secrets mechanism — not in a committed file. Rotate it by
  restarting the server with a new value (this also invalidates sessions).
- There is **no login rate limiting** in v1. The mitigations are the
  loopback default bind and a high-entropy token. Do not expose the UI to
  an untrusted network without a reverse proxy that adds rate limiting
  and TLS (see §7).

## 3. CSRF and DNS-rebinding protection

- Every cookie-session POST form — including the login form (login
  CSRF) — carries a `csrf_token` derived as
  `HMAC-SHA256(server_secret, "csrf:" + session_id)`, where
  `server_secret` is a random 32-byte value generated at server startup
  and **not** the auth token: a leaked CSRF token therefore gives an
  attacker no offline oracle for testing auth-token guesses. Missing or
  wrong tokens get `403`; comparison is constant-time.
  Bearer-authenticated requests are exempt from CSRF (the `Authorization`
  header is not ambient authority a cross-site form can ride) and do not
  create sessions.
- The **`Host` header must be on an allowlist**: `127.0.0.1`, `localhost`,
  and `::1` by default, plus any hosts explicitly added with
  `--allowed-host` (repeatable). Binding `--host 0.0.0.0` does **not**
  widen the allowlist. This blocks DNS-rebinding attacks, where an
  attacker's domain resolves to your loopback address: the request
  arrives with the attacker's hostname in `Host` and is rejected with
  `403` before authentication is even evaluated. Host values are
  normalized (case, trailing dot, port) and malformed values rejected.
  Only allow hostnames you actually serve under; each one you add is a
  name you trust to point at this server. **The allowlist is an
  anti-DNS-rebinding control, not access control:** it checks the name
  the request claims to be for, not who sent it. Anyone who can reach
  the port can simply send `Host: 127.0.0.1` — the token is the actual
  access control. This matters most with Docker / `--host 0.0.0.0`,
  where the port may be reachable from the LAN or beyond: publishing
  the port exposes the login page to that network regardless of the
  Host allowlist, so keep the token strong and prefer loopback-only
  port publishing (`-p 127.0.0.1:8000:8000`).

## 4. Web hardening details

- Request bodies capped at **256 KiB** (`413` beyond); invalid
  `Content-Length` rejected; POSTs must carry
  `Content-Type: application/x-www-form-urlencoded` (`415` otherwise,
  including a missing content type). Sockets have a 30-second timeout,
  and error responses close the connection so an unread body cannot
  poison a keep-alive connection. Report date ranges are capped at
  366 days.
- Only `GET` and `POST` are accepted (`405` otherwise, with `Allow`).
- All user-controlled text is HTML-escaped on render (`html.escape`),
  including in attributes, messages, and error pages. Redirect targets
  are fixed internal paths with an allowlisted message code — no open
  redirects from user input.
- Response headers on every response: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `Cache-Control: no-store`, and a restrictive
  `Content-Security-Policy` (`default-src 'self'`, inline styles only,
  `form-action 'self'`, `base-uri 'none'`, `frame-ancestors 'none'`).
  The server banner does not disclose the Python version.
- The cookie has no `Secure` flag because the built-in server is plain
  HTTP for loopback use; behind a TLS proxy, terminate TLS there and
  consider adding `Secure` at the proxy layer (see §7).

## 5. Input handling beyond the web UI

- **SQL injection:** all queries in `store.py` are parameterized; dynamic
  SQL is limited to fixed fragments and placeholder counts. Employee names
  with quotes or SQL metacharacters are inert data.
- **CSV formula injection:** exports prefix text cells starting with `=`,
  `+`, `-`, `@`, tab, or carriage return with a single quote (and add a
  further quote to values already starting with quotes + a formula
  character), so opening an export in a spreadsheet cannot execute a
  formula smuggled in via an employee/template name. Import removes
  exactly one guard quote, preserving round trips exactly.
  Imports additionally enforce exact headers, ≤5,000 rows, per-cell length
  caps, and strict bounded-integer parsing; bad rows are reported, never
  silently coerced.
- **Markdown injection:** reports backslash-escape Markdown specials and
  neutralize newlines in user text, so a crafted name cannot break report
  tables or inject formatting/links into a shared schedule.
- **Domain validation:** every record validates on construction (lengths,
  ranges, status vocabularies, same-day time ranges); the schema repeats
  the bounds as CHECK constraints. Booleans are rejected as integers,
  ids are bounded to SQLite's int64 range, C0 control characters are
  rejected in names/roles/skills/reasons (terminal/log injection), and
  roles/skills are case-folded identically at every entry point.
- **CLI:** strict `HH:MM` and `YYYY-MM-DD` parsing; expected errors exit 1
  with `Error: ...` and no traceback (no internal paths or stack details
  in normal operation).

## 6. Data at rest and backups

- The SQLite database file is **not encrypted**. Anyone who can read the
  file can read the roster, rates, and time-off reasons. A newly created
  database file (and its WAL sidecars) is chmodded `0600` best-effort.
  Protect it like any business record:
  - Keep it in a directory only the operator account can read
    (`chmod 700` directory).
  - Enable full-disk encryption on the host.
  - Never commit a real `.db` to git (the shipped `.gitignore` excludes
    `*.db*`); never put demo and real data in the same file.
- **Backups:** the database is one file, but WAL mode uses `-wal`/`-shm`
  sidecars while running. Safest: stop the server, then copy the `.db`.
  For a live copy, copy `.db`, `.db-wal`, and `.db-shm` together, or use
  SQLite's online backup (`.backup` in the `sqlite3` CLI). Store backups
  encrypted and off-machine; a backup is as sensitive as the original.
- **Exports** (CSV/Markdown) contain the same sensitive fields. Share
  schedule reports on a need-to-know basis; the cost report includes pay
  information — do not broadcast it to the whole team.
- Demo data is fictional and labelled; it contains no real personal data.

## 7. Deployment guidance

- **Default (recommended):** bind `127.0.0.1`, use the UI from the same
  machine, strong random token. Example token generation:
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- **LAN access:** bind `0.0.0.0` only on a trusted network, set a strong
  token, and add the exact hostname/IP name you browse to via
  `--allowed-host`. Understand that plain HTTP exposes the token and
  session cookie to anyone who can sniff that network.
- **Beyond a trusted network:** do not expose the built-in server
  directly. Put it behind a TLS-terminating reverse proxy that enforces
  HTTPS, adds rate limiting on `/login`, and passes the public hostname
  in `Host` (allowlist it with `--allowed-host`). Keep the app bound to
  loopback so only the proxy can reach it.
- **Docker:** the image runs as a non-root user, takes the token from the
  environment (never bake it into an image or compose file committed to
  git), stores data on a volume, and keeps the loopback Host allowlist
  until you explicitly add your hostname. Remember the allowlist is not
  access control (see §3): publish the port on loopback only
  (`-p 127.0.0.1:8000:8000`) unless you intend LAN exposure, in which
  case the token is the only gate. There is intentionally no
  unauthenticated health endpoint; probe the TCP port or `GET /login`
  with an allowed `Host` header, and never put the token in a
  healthcheck command.
- **Dependencies:** there are none beyond the Python standard library,
  which removes supply-chain risk from third-party packages. Keep Python
  itself patched; CI tests 3.11 and 3.12.

## 8. Known limitations (v1)

- Single shared token; no per-user identity, permissions, or audit log.
- No login rate limiting or account lockout (sessions do expire after
  12 hours and are capped at 1000).
- Plain HTTP in the built-in server; no `Secure` cookie flag.
- Database and backups unencrypted by the application.
- No protection against a malicious or careless operator, host compromise,
  or someone with filesystem access — by design (see threat model).

If your deployment needs any of these, treat ShiftDesk Pro as the local
planning core and add the missing layer (reverse proxy, OS permissions,
encrypted volume, external backup encryption) around it — or choose a
multi-user workforce platform instead.
