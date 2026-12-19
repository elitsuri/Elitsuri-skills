# FleetDesk Pro — Security

FleetDesk Pro is a local-first application: one SQLite file, no
accounts, no cloud, no telemetry, nothing sent anywhere. This
document describes the threat model and the controls that follow
from it. It is a description of the shipped design, not a guarantee;
review it against your own deployment before exposing the web UI
beyond your own machine.

## Threat model

**Assumed trusted:** the operator, the machine and OS account
running FleetDesk, and the database file itself. Anyone who can read
the database file can read the fleet record; anyone who can write it
can change it. Protect it like any other business file (disk
encryption, backups, OS permissions).

**Assumed untrusted:** network callers of the web UI, CSV files
being imported, and text stored in records (names, notes, vendors)
when it is later rendered into HTML, Markdown, CSV, or terminal
output. A malicious or careless value in any of these must not
execute code, forge output, or leak the access token.

**Out of scope:** multi-user authorization (there is one operator
and one token), protection against a compromised host, and transport
encryption — the built-in server speaks plain HTTP and is meant for
loopback or for sitting behind a TLS reverse proxy you control.

## Web UI controls

- **Token authentication on every route.** The master token comes
  from the `FLEETDESK_TOKEN` environment variable (16-512
  characters, letters/digits and `. _ ~ -` only; anything else is
  rejected at startup). On a loopback bind only, a missing token
  is generated (`secrets.token_urlsafe(24)`) and printed once to
  stderr; a non-loopback bind without `FLEETDESK_TOKEN` fails
  closed and refuses to start. The master token is accepted only
  via `Authorization: Bearer <token>` — never in a URL query
  string, where it would leak into logs and browser history — and
  is compared with `hmac.compare_digest`. It is never logged.
- **Derived, expiring session cookie.** `POST /login` exchanges
  the master token for a `fleetdesk_token` cookie whose value is
  `v1.<expiry>.<HMAC>` keyed by the master token (12-hour expiry,
  HttpOnly, SameSite=Strict; `Secure` when
  `FLEETDESK_COOKIE_SECURE=1`, for TLS deployments). The cookie
  never contains the master token, a raw master token presented as
  a cookie is rejected, and tampering with the expiry breaks the
  signature. Sessions are stateless: logout clears the browser
  cookie only, and a copied session value remains valid until it
  expires — rotate the master token to revoke immediately.
- **Login throttling.** Failed logins are counted per client IP
  (in-memory, bounded table; the direct connection address, so
  behind a reverse proxy all clients share the proxy's bucket);
  after 5 failures that IP is locked out for 60 seconds (HTTP 429
  with `Retry-After`), even with the correct token. A successful
  login resets the counter.
- **Host-header allowlist.** Requests whose Host is not
  `127.0.0.1`, `localhost`, or `[::1]` (optional port) are rejected,
  which blocks DNS-rebinding attacks against a loopback server.
  Setting `FLEETDESK_ALLOW_ANY_HOST=1` disables this for reverse-proxy
  deployments where the proxy is the trust boundary; only do that
  when you understand the trade-off.
- **CSRF protection.** Cookie-authenticated POSTs require an
  `X-CSRF-Token` header or form field equal to an HMAC of the
  master token. Bearer-authenticated POSTs are exempt because
  browsers do not attach Authorization headers cross-site.
- **Security headers on every response:**
  `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, and
  `Content-Security-Policy: default-src 'none'; style-src
  'unsafe-inline'; form-action 'self'`. The `Server` header is
  empty — no server or Python version is advertised.
- **Bounded, strictly typed input.** JSON bodies are capped at
  64 KB; field types are checked strictly (no string-to-number
  coercion); errors return `{"error": ...}` with 400/401/403/404/409
  mapping and no stack traces.
- **Output escaping.** All HTML is escaped with `html.escape`;
  stored text cannot inject markup or script.

## CLI controls

- The token is never a command-line argument (shell history and
  process listings would leak it); environment variable only, or
  generated on a loopback bind. `serve` validates the port
  (1-65535) and token charset before opening anything.
- Errors print `Error: ...` to stderr with exit code 2; no
  tracebacks, no internal paths beyond what the operator typed.
- Stored text is escaped to a single line on output, so a note
  containing newlines cannot forge additional result lines.
- Integer arguments are parsed strictly and length-bounded before
  conversion.

## Data-layer controls

- **Parameterized SQL values** — every value is bound as a
  parameter; the only dynamically assembled SQL fragments are fixed
  strings chosen from closed sets in the code (internal table
  names, optional WHERE clauses, savepoint names), never user
  input.
- **Validation in depth:** domain dataclasses validate types and
  ranges; SQLite CHECK constraints mirror the rules; the service
  layer enforces cross-record rules (assignment overlap, odometer
  monotonicity, plan ownership).
- **Text hygiene:** C0/C1 control characters and bidirectional/format
  characters (U+202A–U+202E, U+2066–U+2069, U+200E, U+200F, U+FEFF)
  are rejected in text fields, preventing terminal-escape and
  bidi-spoofing tricks in names and plates. Notes may contain
  newline/tab and are escaped on output.
- **Database file permissions:** a new database file is
  pre-created mode 0600 before SQLite opens it (never briefly
  world-readable under a permissive umask); an existing file and
  WAL sidecars present at open are tightened to 0600 where the OS
  allows.
- **Audit log without values:** the audit table records
  table/record/action only, so it cannot become a second copy of
  personal data.
- **No floats for money:** integer cents, millilitres, and
  kilometres throughout, so totals cannot drift.

## CSV controls

- Export prefixes cells starting with `=`, `+`, `-`, `@`, tab, or CR
  with `'` so a spreadsheet cannot interpret stored text as a
  formula; import strips the guard for exact round-trips.
- Import is bounded (5 MB, 10,000 rows), requires the exact header,
  reports row-level errors, and routes rows through the service
  layer — imported data gets no validation bypass. History rows
  are applied in odometer order; the odometer reconciliation that
  lets an exported history restore into a fresh database applies
  only when the vehicle has no records of that kind yet, and the
  pre-import odometer is restored afterwards.
- Export files are created owner-only (mode 0600, existing files
  tightened); exporting to stdout leaves handling to the operator.

## Report controls

Markdown reports escape pipes, backslashes, newlines, leading
`#`/`>`/`-`, angle brackets, `&` (entities stay literal), and the
autolink triggers in bare URLs (`://`, `www.`) and email
addresses (`@`) in user text, so a crafted name or note cannot
break tables or inject headings, HTML, entities, or links into a
shared report. Reports state they were generated locally and are never
sent anywhere by the application.

## Deployment guidance

1. Prefer loopback: `fleetdesk serve --host 127.0.0.1` (the default).
2. If other machines must reach it, put a TLS reverse proxy in front,
   set a long random `FLEETDESK_TOKEN` (required for any
   non-loopback bind) and `FLEETDESK_COOKIE_SECURE=1`, and only
   then consider `FLEETDESK_ALLOW_ANY_HOST=1`.
3. In Docker, pass the token via the `FLEETDESK_TOKEN`
   environment variable (for example from your orchestrator's
   secret store), never bake it into the image. The container
   binds `0.0.0.0`, so the token is required — there is no
   generated-token fallback — and the port should be published
   on loopback only (`-p 127.0.0.1:8765:8765`) unless a TLS
   reverse proxy fronts it. Keep the `/data` volume on storage
   you back up.
4. Back up the single database file; that is the whole state.
   Restore is copying it back while the server is stopped.
5. Treat exported CSVs and reports as business data — they contain
   driver names and licence details if you entered them.

## Reporting a vulnerability

If you find a security issue in FleetDesk Pro, please report it
privately to the maintainer of your copy/distribution with a
minimal reproduction, rather than publishing exploit details first.
