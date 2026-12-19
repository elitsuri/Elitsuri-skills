# ChildcareDesk Pro — Security

ChildcareDesk Pro stores sensitive information about children,
guardians, and staff. It is designed so that data never has to leave
the center's own computer.

> ChildcareDesk Pro is an operations tool, not medical, legal, or
> regulatory advice. You remain responsible for complying with local
> childcare, privacy, and data-protection regulations.

## Security model in one paragraph

Local-first, single database file, no accounts, no cloud, no
telemetry, no external resources. The optional web interface binds to
loopback by default and requires a secret token. All input is
validated, all SQL is parameterized through the service layer, all
HTML output is escaped, and CSV exports are guarded against
spreadsheet formula injection.

## Data at rest

- All records live in one SQLite file (default `childcaredesk.db`,
  or the `--db` path / `CHILDCAREDESK_DB`). While running, SQLite may
  also use `-wal` and `-shm` companion files.
- The database is **not encrypted** by the application. Protect it
  with operating-system account permissions, full-disk encryption
  (BitLocker / FileVault / LUKS), and physical security of the PC.
- Backups are copies of the database file or CSV exports. Store
  backups encrypted and access-controlled; a backup contains the
  same sensitive data as the live database.
- Demo data is fictional. Never load the demo into a database that
  contains real records — the software refuses to, but keep demo and
  real database files separate anyway.

## Web interface

- **Bind address:** `127.0.0.1` by default (port 8772). Only devices
  on the same computer can reach it. Binding to `0.0.0.0` or a LAN
  address is possible but strongly discouraged; if you must, put it
  behind a properly configured reverse proxy with TLS and treat the
  token as a password. Never expose it directly to the internet.
- **Authentication:** a secret token is required on every request.
  Supply it via `CHILDCAREDESK_TOKEN`, or let `serve` generate one
  and print the `?token=` URL once. Opening that URL sets an
  HttpOnly, SameSite=Strict cookie; `Authorization: Bearer` is also
  accepted. Token comparison is constant-time.
- **Token hygiene:** use a long random token, do not share the token
  URL, and rotate it by restarting with a new `CHILDCAREDESK_TOKEN`.
  Anyone with the token has full access — there are no per-user
  roles. Only give it to staff who need full access.
- **Host-header check:** when bound to loopback, requests whose Host
  header is not `localhost` / `127.0.0.1` / `[::1]` (optional port)
  are rejected, which blunts DNS-rebinding attacks from malicious
  websites.
- **CSRF:** every POST form carries a CSRF token derived from the
  auth token via HMAC; cross-site form posts cannot forge it.
- **Headers:** Content-Security-Policy `default-src 'none';
  style-src 'unsafe-inline'; form-action 'self'; base-uri 'none';
  frame-ancestors 'none'`, plus `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, and `X-Frame-Options: DENY` on
  every response.
- **XSS:** all user-entered data is HTML-escaped before rendering.
  No external scripts, styles, fonts, or images are loaded.
- **Request limits:** request bodies are capped at 64 KiB; oversized
  requests are rejected.

## Application-level protections

- **Input validation:** strict types and formats (ISO dates/times,
  integer cents, controlled vocabularies, length and control-
  character checks). Money parsing rejects floats, booleans,
  thousands separators, and exponents.
- **SQL injection:** all queries use bound parameters; table names in
  CSV export/import come from a fixed allowlist.
- **CSV formula injection:** exported cells starting with `=`, `+`,
  `-`, `@`, tab, or CR are prefixed with `'` so spreadsheet programs
  treat them as text, not formulas.
- **CSV import:** exact header match required; import is atomic —
  any error rolls back the whole import, so a bad file cannot leave
  partial data.
- **Business-rule integrity:** capacity, pickup authorization,
  duplicate tuition, and overpayment checks run inside
  `BEGIN IMMEDIATE` transactions with schema constraints as backstops.

## Docker notes

The image runs as a non-root user and stores data in the `/data`
volume. Set `CHILDCAREDESK_TOKEN` to a long random value. Publish the
port to loopback only (`-p 127.0.0.1:8772:8772`). The container
listens on `0.0.0.0` internally so the published port can reach it;
exposure control is the host-side port binding.

## Operational recommendations

1. Run the software on a dedicated, password-protected staff PC with
   disk encryption and automatic screen lock.
2. Keep the database and backups out of shared/cloud-synced folders
   unless your privacy obligations permit it and the folder is
   access-controlled.
3. Back up regularly (copy the database while the software is
   stopped, or export CSVs) and test restoring a backup.
4. Limit who knows the web token; rotate it when staff leave.
5. Keep Python and the operating system updated.
6. Collect only the child/guardian data you actually need, and
   delete records when your retention obligations allow.

## Reporting a vulnerability

If you believe you have found a security issue, please contact the
vendor privately with a description and reproduction steps, and allow
reasonable time for a fix before public disclosure. Do not include
real child or family data in a report — use fictional examples.
