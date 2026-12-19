# PharmacyDesk Pro - Security

## 1. Security model

PharmacyDesk Pro is **local-first**. The application, the database,
and the web interface run on the pharmacy's own computer. There is no
cloud account, no telemetry, and no outbound network traffic in
normal operation. The security boundary is therefore the machine
itself, plus the token that protects the local web interface when it
is exposed beyond loopback.

Price note: the $49 package is the same code described here; there is
no separate "secure edition".

## 2. Data protection

- All data lives in one SQLite file chosen by the operator
  (`--db`, `PHARMACYDESK_DB`, or `pharmacydesk.db` by default).
- Protect that file with operating-system account permissions and
  full-disk encryption. Anyone who can read the file can read the
  pharmacy's records; anyone who can write it can change them.
- Backups are file copies. Encrypt backup media and store copies
  off-site. Copy the `-wal` file alongside the database, or back up
  while the application is closed.
- Demo data is entirely fictional. Never enter real patient or
  customer details into a demo database you intend to share.
- Sales are voided, never deleted; payments are voided, never
  deleted; every stock change writes a movement row. This preserves
  an audit trail inside the database. It is not a substitute for
  backups or for regulated record-keeping.

## 3. Web interface

The web server uses Python's standard-library `ThreadingHTTPServer`.

- **Bind policy.** The default bind is localhost on port 8771.
  Binding to a non-localhost address **without a token is refused**
  (`ValueError` at startup), as is a non-localhost token shorter
  than 16 characters.
- **Authentication.** Set `PHARMACYDESK_TOKEN` to require a token.
  A browser presents it once as `?token=...`; the server then sets an
  `HttpOnly`, `SameSite=Strict` cookie with a 12-hour `Max-Age` and
  redirects (303) to the same URL with the token stripped, so it
  does not linger in the address bar or history. API-style clients
  may send an
  `Authorization: Bearer <token>` header instead.
- **Constant-time comparison.** Tokens are compared with a
  constant-time function to avoid timing side channels.
- **CSRF.** Every HTML form POST requires a CSRF token bound to the
  session. Bearer-authenticated requests are exempt because they do
  not ride on ambient cookie authority.
- **Host allowlist.** Requests are accepted only for localhost,
  loopback addresses, or the configured host, which blocks DNS
  rebinding against a local server.
- **Security headers.** Responses set
  `Content-Security-Policy: default-src 'self'`,
  `X-Content-Type-Options: nosniff`, and `X-Frame-Options: DENY`.
- **Output encoding.** All user-controlled values are HTML-escaped
  before rendering; there is no raw-HTML path for stored data.
- **Request limits.** Request bodies are capped at 1 MB.
- **Error handling.** Errors return clean messages with no stack
  traces and no internal file paths. Successful form posts redirect
  (303) so refreshes do not resubmit.

### Exposing the web UI on a LAN

If staff need the web UI from other machines on a trusted local
network:

1. Set a long, random `PHARMACYDESK_TOKEN`.
2. Bind explicitly, for example
   `pharmacydesk serve --host 0.0.0.0 --port 8771`.
3. Put a TLS-terminating reverse proxy in front of it, or restrict
   the port with the host firewall to trusted addresses. The built-in
   server speaks plain HTTP; the token and data are not encrypted on
   the wire without a proxy.
4. Never expose the port directly to the internet.

## 4. Input validation

All input crosses a strict validation layer before it reaches the
database:

- Money is accepted as decimal strings only, at most two decimals,
  parsed to integer cents, and capped (including sale line,
  subtotal, tax, total, and purchase-order totals). Booleans,
  floats, thousands separators, and exponent notation are rejected.
  Only ASCII digits are accepted in money, dates, and integers;
  non-ASCII decimal digits are rejected rather than normalized.
- Dates must be real ISO `YYYY-MM-DD` dates within a sane year
  range. Sale, refill, and payment dates are additionally bounded
  to one day in the future and 366 days in the past.
- Text fields are stripped, length-capped, and reject C0/C1 control
  characters and bidirectional formatting controls. Emails must
  have a simple valid shape when present.
- Enumerations (categories, statuses, payment methods, movement
  types) are validated against fixed vocabularies.
- Quantities and counts are range-checked integers; booleans are not
  accepted where numbers are required.
- All SQL uses bound parameters; no string-built queries with user
  data. Foreign keys are enforced.
- CSV import validates headers, types, enums, dates, and foreign
  keys, rejects duplicate unique keys, and applies atomically. It
  also enforces category-derived safety flags, batch on-hand not
  above quantity received, payments not above the sale total, one
  row per product per prescription, strict `created_at`
  timestamps, and marks the batch recalled when an open recall is
  imported. Oversized import files are rejected by size before
  they are read, and CLI export refuses to overwrite an existing
  file without `--force` and never overwrites the database file.
  CSV export neutralizes spreadsheet formula injection by prefixing
  dangerous leading characters (`=`, `+`, `-`, `@`, tab, carriage
  return, `|`), including after leading spaces or a byte-order
  mark, while keeping negative numbers numeric.

## 5. Business-rule guards

These are safety controls, not just convenience:

- Expired, quarantined, recalled, and not-yet-received batches can
  never be sold; allocation is FEFO. Stock cannot be added to a
  quarantined or recalled batch by receipt, adjustment, or count.
- The `controlled` and `prescription` categories always derive
  their safety flags (controlled implies prescription-required),
  in the service layer, on CSV import, and by database CHECK on
  new databases.
- Prescription-required and controlled products require a valid
  prescription belonging to the customer, with remaining quantity;
  every product named on a prescription is limited by its
  remaining quantity. Refills start a new dispensing cycle, and
  voiding a pre-refill sale cannot restore quantity into the new
  cycle.
- While a draft stock count is open, counted batches cannot be
  sold, received into, adjusted, or returned to by a void.
- A recorded allergy matching the product name or manufacturer
  blocks the sale; matching ignores case, accents, and zero-width
  characters.
- Payments cannot exceed the sale total; voided sales expose the
  refund owed instead of hiding it.
- Every mutation is transactional: a failed sale changes nothing.

PharmacyDesk Pro remains an operations tool. It does not perform
drug-interaction checking and does not replace regulated pharmacy
systems or professional judgment.

## 6. Dependencies and supply chain

The application uses only the Python 3.11+ standard library, so there
are no third-party runtime dependencies to audit or patch. Keep Python
itself updated. The optional Windows executable is built locally with
PyInstaller via `build-exe.bat`; build it from source you trust and
scan the result with your normal endpoint protection.

## 7. Reporting issues

If you find a security problem, stop exposing the web interface
beyond loopback, preserve the database file for analysis, and contact
TITAN Software Labs with a description of the issue and the version
in use. Do not include real customer data in a report.
