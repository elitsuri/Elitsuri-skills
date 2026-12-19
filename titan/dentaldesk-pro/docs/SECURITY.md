# DentalDesk Pro - Security Model

DentalDesk Pro holds patient contact details, allergy notes, visit
notes, and billing history. Treat the database file and any export as
sensitive health-adjacent data, even though the product is a
management tool and not a certified medical-record system.

## 1. Threat model in scope

- A curious or malicious device on the clinic LAN reaching the web
  dashboard.
- Accidental exposure: serving on all interfaces without realising,
  sharing a demo database that contains real data, leaking CSV
  exports, committing the database or token to source control.
- Data tampering through the application itself: erasing paid charges,
  rewriting stock history, double-charging a completed plan item.
- Loss of the single database file (disk failure, theft, ransomware).

Out of scope: a compromised clinic computer or OS account (if an
attacker owns the machine, local-first software cannot protect data at
rest without full-disk encryption, which is the operator's layer),
nation-state attackers, and regulatory certification.

## 2. Web dashboard authentication

- The dashboard token comes from the environment variable
  `DENTALDESK_TOKEN` and is used exactly as set: it is never
  stripped, so surrounding whitespace is part of the token (do not
  add any). Choose a long random value - at least 16 characters is
  enforced on non-loopback binds, 24 or more is recommended;
  generate one with a password manager or
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
- **Mandatory token rule:** `dentaldesk serve` refuses to bind a
  non-loopback address (anything other than 127.0.0.1, ::1, or
  localhost) when `DENTALDESK_TOKEN` is unset or empty. The refusal
  happens before the socket opens, with an error explaining why. The
  shipped Dockerfile binds 0.0.0.0, so a container started without
  `-e DENTALDESK_TOKEN=...` will refuse to serve - that is intended.
- Login compares the submitted token in constant time. Success
  creates a random server-side session (`secrets.token_urlsafe`,
  24-hour expiry); the browser holds only the session id in an
  `HttpOnly`, `SameSite=Strict` cookie. Logout revokes the session
  server-side, so replaying the old cookie fails; sessions also end
  on restart.
- Every POST requires a CSRF token: a per-session token for cookie
  sessions, a server-level token (fetched from any form page) for
  bearer-token and no-token loopback requests, and a pre-login
  cookie-plus-form-token pair for the login POST itself.
- Host headers are allow-listed: loopback names, the bind host, any
  IP-literal Host (IPv4/IPv6, including LAN addresses) when a token
  is configured, and hostnames in `DENTALDESK_ALLOWED_HOSTS`
  (comma-separated). Other hostnames are rejected, which blunts DNS
  rebinding. Duplicate Host/Content-Length headers and malformed
  Content-Length values are rejected, bodies are capped at 64 KiB,
  and any response sent before the request body is consumed closes
  the connection. Login failures are throttled per IP (10/5 min)
  and globally (50/5 min).
- All rendered values are HTML-escaped; patient names and notes are
  attacker-controlled strings as far as the web layer is concerned.

## 3. Network exposure guidance

- Default bind is loopback (127.0.0.1:8765): only the clinic machine
  itself can reach the dashboard. Prefer this unless front-desk
  machines genuinely need access.
- For LAN access, bind 0.0.0.0 with a token set, and restrict port
  8765 to the clinic subnet with the host firewall.
- Do not expose the dashboard directly to the public internet. If
  remote access is required, put it behind a reverse proxy with TLS
  and its own authentication, or a VPN, and keep the token in place
  as a second layer. The built-in server speaks plain HTTP; on an
  untrusted network the token and patient data would travel in clear
  text without that outer layer.
- There is no telemetry, no update check, and no outbound network
  call in the CLI or server. The only listening socket is the one
  `serve` opens.

## 4. Data at rest

- The SQLite file (`DENTALDESK_DB`, default `./dentaldesk.db`) is not
  encrypted by the application. It is created owner-only (0600,
  including WAL/SHM sidecars when present); still protect it with OS
  account security, full-disk encryption, and encrypted backups.
  Anyone who can copy the file has the data.
- In Docker, the database lives on the `/data` volume and the process
  runs as a non-root user; apply the same backup and permission
  discipline to the volume.
- CSV exports are plain text covering all twelve tables. Export
  refuses to write through symlinks and writes each file atomically
  (temp file plus replace); import refuses symlinked CSV files and
  validates every row against the domain rules before writing.
  Store exports where you store other sensitive documents, and
  delete them when the accountant is done.
- Never commit the database, exports, or `DENTALDESK_TOKEN` to git.
  The demo data shipped in `examples/` is fictional; a database you
  seeded with `dentaldesk demo` and then typed real patients into is
  not.

## 5. Application-level integrity controls

- Money in integer cents; no floating-point drift in balances.
- Charges are voided, never deleted, and only with a recorded reason;
  void protection blocks voiding that would erase paid history.
- Supply movements are append-only with reasons; stock history cannot
  be quietly rewritten through the application.
- Completing a plan item creates its charge in the same transaction
  and exactly once, linked both ways; re-completion is rejected,
  including under concurrent attempts (conditional updates inside
  `BEGIN IMMEDIATE` transactions).
- Appointment conflicts, plan gating (add only to draft, complete
  only on approved), lab status order (cancel allowed from any
  non-fitted state), and recall uniqueness are enforced in the
  service layer shared by CLI and web, inside transactions, so
  neither interface can bypass them.
- Parameterised SQL everywhere; no string-built queries with user
  input. CSV import validates domain rules and cross-references and
  rolls back on any bad row. Text fields reject control characters,
  and CLI output sanitizes them, so stored text cannot inject
  terminal escapes.

## 6. Operator checklist

1. Set a long random `DENTALDESK_TOKEN` (16+ characters enforced,
   24+ recommended, no surrounding whitespace) before any
   non-loopback serve.
2. Keep the dashboard on loopback or a firewalled clinic LAN; never
   port-forward it to the internet as-is.
3. Restrict database file permissions; enable disk encryption.
4. Back up the database file regularly, encrypt backups, and test a
   restore. A backup you have never restored is a hope, not a backup.
5. Treat CSV exports and screenshots of the dashboard as patient data.
6. Use demo mode only with fictional data; keep demo and real
   databases in clearly separate files.
7. Update Python and the host OS; DentalDesk Pro itself has no
   third-party runtime dependencies to patch.
8. When staff leave, rotate `DENTALDESK_TOKEN` and restart the server
   to drop existing sessions.

## 7. Reporting issues

Report suspected security issues to TITAN Software Labs through the
channel you purchased or downloaded the product from, with steps to
reproduce and the version (`dentaldesk --version` if available, else
the package version 1.0.0). Please do not include real patient data in
a report; fictional reproduction data is enough.
