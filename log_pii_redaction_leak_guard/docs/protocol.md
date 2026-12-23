# Protocol — Log PII Redaction Leak Guard

## Export schema

Top level (unknown fields rejected anywhere; present-but-null rejected
except the nullable fields marked †):

| Field | Type | Notes |
|---|---|---|
| `generated_at` | string, required | timezone-aware ISO-8601 |
| `origin` | string †, optional | exporter name; masked in `--masked` |
| `sampling` | object, required | see below |
| `events` | list, required, ≤ 10,000 | sampled log/analytics events |
| `sinks` | list, required, ≤ 1,000 | destinations |
| `field_policies` | list, required, ≤ 5,000 | per-field classification/redaction |
| `declared_summary` | object †, optional | cross-checked if present; absent or partial (incl. `{}`) = warning + skipped check for missing fields |
| `policy` | object, optional | embedded policy (exporter-controlled; pin `--policy`) |

`sampling`: `sampling_rate` (number, 0 < r ≤ 1), `total_events_in_window`
(int), `sampled_events` (int). `sampled_events` must equal the number of
exported events, must not exceed the total, and `sampling_rate` must be
consistent with sampled/total within max(0.001 absolute, 2% relative);
any mismatch is an unwaivable integrity failure (`sampling-mismatch`).

Event: `id` (unique), `timestamp` (timezone-aware), `sink_id`, `message`
(≤ 20,000 chars), `fields` (object; nested objects/lists allowed, leaf
paths use dots and `[]` for list items, e.g. `ctx.email`, `tags[]`).

Sink: `id` (unique), `kind` (`internal` | `third_party`),
`retention_days` (int), `region` (string †), `encryption_at_rest`
(bool), `access_controls` (list of non-empty strings; at least one must
be substantive — ≥3 chars with a letter — for a PII sink),
`dpa_declared` (bool), `consent_basis` (string †; substantive means
≥8 chars, not a status word), `receives_pii` (bool, declared; observed
PII/secret content contradicting `false` is integrity-class). Secret
content routed to a third-party sink fails unwaivably
(`secret-to-third-party-sink`), DPA or not.

Field policy: `field` (path, unique), `classification`
(`public` | `internal` | `pii` | `secret`), `allowed_in_logs` (bool),
`redaction_method` (`drop` | `hash` | `tokenize` | `mask` | `truncate` |
`none`), optional nullable `hash_salted`, `hash_keyed` (bools),
`mask_visible_chars` (int), `truncate_visible_chars` (int). A declared
ancestor covers nested paths (declaring `ctx` covers `ctx.email`); the
nearest declared ancestor wins.

Sensitive-name lexicon: a field leaf name can imply sensitivity the
declared classification cannot downgrade. Secret-implied tokens/pairs
include password/passwd/pwd/passphrase, secret, api_key/api_secret,
private_key, client_secret, access/auth/refresh token, session_id/token,
credential, cookie, bearer, jwt, otp, cvv/cvc, pin_code (camelCase and
snake_case both tokenized; metadata names such as `token_count`,
`session_duration`, `author` are excluded). PII-implied include email,
phone/mobile, ssn, card_number/credit_card, iban, passport, username,
dob/date_of_birth, address, full/first/last name, account_number,
tax_id. A secret-implied field classified as anything but `secret`
fails unwaivably (`sensitive-field-misclassified`); a PII-implied field
classified public/internal fails when redaction is `none`, else warns.
A raw value in a sensitively-named field is recorded as a leak
(`sensitive-secret-value` / `sensitive-pii-value`) regardless of
declared class, unless the declared redaction shape verifies: hash =
digest-shaped (hex 32/40/56/64/96/128, base64 of 16/20/28/32/48/64
bytes, bcrypt, argon2), tokenize = token reference (UUID, digest,
`tok_…` prefix, or opaque mixed-class token), mask = masked form
(≥3 mask chars, visible chars within cap, masked-email form allowed),
truncate = visible length within `truncate_visible_chars` /
`mask_visible_chars` / `max_mask_visible_chars` (truncate visibility is
capped like mask). Shape failure is `redaction-shape-mismatch` plus the
leak. Placeholder/masked values never flag.

Declared summary (cross-checked when present; a partial summary warns
and the missing fields are counted as a skipped check — `{}` does not
evade the cross-check):
`total_leaks`, `secret_leaks`, `pii_leaks`, `events_with_leaks` (ints,
exact), `redaction_coverage` (number; share of pii/secret field policies
whose method is not `none`, compared within `declared_tolerance`).
Leak counts are post-allowlist observed detector hits.

## Never-print invariant

A detected value never appears in any output: text report, JSON report,
masked report, stderr, error messages, or CLI argument errors (argparse
errors never echo the offending argument). Findings carry detector type,
field path, subject id, count, and `value_fingerprints` — 16 hex chars
of `sha256(per-run random salt || normalized value)`, for dedup within
one report only. Scanning covers messages, nested field values (string
and numeric), **every object key anywhere in the export**, and metadata
strings: `origin`, `generated_at`, event id / sink_id / timestamp, sink
id/kind/region/consent_basis/access_controls, and field-policy
field/classification/redaction_method. Any such string matching a
detector is flagged as a leak and pseudonymized (`id-<hash>`, control
characters included) before printing; `generated_at` is echoed only when
it is a valid timestamp, `origin` only through the same pseudonymizer.
Unknown field names and invalid enum values are never echoed (context is
structural, e.g. `events[3]`), because an exporter-controlled string can
itself be the secret. Policy waiver/allowlist strings (reasons,
approvers) are never printed and are format-validated instead. Tests
assert fixture values are absent from all outputs, masked included.

## Detectors

Scanning covers the surfaces above. Overlapping matches resolve by
priority: secret > card/IBAN > email/phone/geo/ssn/public-ip > entropy
(a JWT is not also an entropy token; a connection string is not also a
generic URL credential). Placeholder values (`[REDACTED]`, `***`,
`${password}`, `true`, …) never flag. Every pattern uses bounded
quantifiers plus a substring pre-check, so hostile strings at the 100k
cap (`a.`×50000, `Ab1-`×25000, `a-`×50000, `word.`×20000) scan in
linear-ish time — timing regression-tested at <2s total.

| Detector | Class | Validation / false-positive controls |
|---|---|---|
| `email` | pii | local (≤64)/domain shape, no `..`, TLD 2–24 letters. Reserved domains (`example.com/.org/.net` and subdomains, `.example/.test/.invalid/.localhost`) and scp-like `git@github.com:org/repo` do not flag |
| `phone` | pii | E.164 `+` form, `00`-prefixed international form, or NANP formatted `(415) 222-0132` / `415-222-0132` with area/exchange starting 2–9 (7–15 digits). Fictional 555-0100..0199 numbers, plain digit runs (ids), dates, and timestamps do not flag in text; a numeric value in a phone-named field always flags |
| `payment-card` | critical | 13–19 digits, contiguous or space/dash/dot/slash/newline grouped, **Luhn-valid** and issuer-prefix/length sane (Visa, Mastercard incl. 2221–2720, Amex, Discover, Diners, JCB, UnionPay, Maestro). Numeric (non-string) card values flag too — a 16–19 digit integer is a finding, not an input error. Luhn-invalid numbers do not flag |
| `iban` | critical | known country code with exact country length, **mod-97 = 1**, spaced or compact, any case (lowercase/mixed included) |
| `jwt` | secret | three base64url parts; header decodes to JSON with a known `alg`; payload decodes to a JSON object. JWT-shaped strings failing decode do not flag |
| `aws-access-key` | secret | `AKIA`/`ASIA`/`ABIA`/`ACCA` + 16 uppercase alphanumerics |
| `generic-api-key` | secret | known prefixes: `sk-…`, `ghp_/gho_/…`, `github_pat_`, `xox[baprs]-`, `AIza…` (39 chars), `sk/pk/rk_live_` and `_test_`, `glpat-`, `whsec_`, SendGrid `SG.<22>.<43>`, Twilio `SK`+32 hex, Slack `hooks.slack.com/services/…` and Discord webhook URLs |
| `bearer-auth` | secret | `Bearer` / `Token` / `ApiKey` / `API-Key` + ≥10 token chars that look token-like: plain English words and hyphenated phrases (`Bearer authentication failed`) do not flag |
| `basic-auth` | secret | `Basic` + base64 that decodes to printable `user:password` |
| `private-key-pem` | secret | `-----BEGIN … PRIVATE KEY-----`, any case (public key / certificate do not flag) |
| `url-credential` | secret | userinfo password in any `scheme://user:pass@…` (empty user `scheme://:pass@…` included, scheme length bounded), or `password/token/api_key/secret/auth/…=` query parameter with a non-placeholder, non-status value |
| `connection-string` | secret | known DB/queue schemes (`postgres`, `mysql`, `mongodb+srv`, `redis`/`rediss`, `amqp`, …) with embedded password, empty user included |
| `credential-assignment` | secret | `password/secret/api_key/client_secret/session_id/aws_secret_access_key/…` `[:=]` value, plain or JSON-style (`{"password": "…"}`), quoted or not. Placeholder values and plain English status phrases (`password: policy-violation`, `secret: rotation-scheduled`) do not flag |
| `geo-coordinates` | pii | `lat, lng` pair, labeled pair in either order (`lng=… lat=…`, JSON-quoted labels included), or a single labeled `lat=`/`lng=`, within valid ranges, with more decimals than `max_geo_decimals` (default 2). Numeric **and string-numeric** sibling `lat`/`lng` fields (either order, single precise coordinate included) are checked by decimal precision too |
| `ssn` | pii | US SSN `AAA-GG-SSSS` with valid ranges (area 001–899 except 666, group/serial non-zero) |
| `public-ip` | pii (warning) | public IPv4 only: private/loopback/link-local/CGNAT/documentation/benchmark/multicast/reserved ranges exempt. Warning-class because version strings can resemble addresses; waivable/allowlistable. IPv6 is not detected |
| `sensitive-secret-value` / `sensitive-pii-value` | secret / pii | raw value observed in a sensitively-named field without a verifying redaction shape (see lexicon above) |
| `high-entropy-token` | heuristic | length ≥ `entropy_min_length` (20), Shannon ≥ `entropy_min_bits_per_char` (4.0), ≥3 character classes, ≥8 distinct chars. UUIDs never flag; pure hex (git SHAs/hashes) flags only at ≥32 chars in a sensitively named field; Kubernetes pod names and dated file paths do not flag. In sensitively-named fields the bar lowers (length ≥16, ≥3.0 bits/char, ≥2 classes) so 2-class session tokens flag. Values in declared `hash`/`tokenize` fields are exempt from this heuristic only when the shape verifies (or the field name is not sensitive) |

Other national-id detectors are deliberately omitted: without a
jurisdiction checksum, guessing would produce false positives and false
assurance. The US SSN format above is the one exception, and only with
valid area/group/serial ranges.

Normalization for hashing (allowlist + fingerprints): email lowercased,
card digits only, IBAN compact uppercase, phone `+digits` (E.164) or
10-digit NANP, others the exact matched secret/token value.

## Rules

Run `explain <rule>` for any rule. Summary: `schema-validation`,
`empty-export`, `stale-export`, `secret-leak` (integrity),
`payment-card-leak`, `iban-leak`, `pii-leak`, `high-entropy-token`,
`undeclared-field`, `field-not-allowed-in-logs`,
`unredacted-sensitive-field`, `unsalted-hash`, `mask-too-visible`,
`dangling-sink-reference`, `third-party-pii-no-basis`,
`pii-retention-too-long`, `unencrypted-pii-sink`,
`pii-sink-no-access-controls`, `sink-pii-declaration-mismatch`
(integrity), `declared-summary-mismatch` (integrity),
`sampling-mismatch` (integrity), `sampling-too-thin`, `small-sample`,
`policy-weakening` (integrity), `waiver-invalid`, `waiver-expired`,
`allowlist-invalid`, `allowlist-expired`, `allowlist-suppressed`
(warning; suppression never yields a clean PASS),
`missing-declared-summary` (absent or partial), `sink-region-unknown`,
`sensitive-field-misclassified` (unwaivable),
`redaction-shape-mismatch`, `secret-to-third-party-sink` (unwaivable).

A sink "receives PII" if it declares `receives_pii: true` **or** PII is
observed routed to it (a pii/secret-classified or sensitively-named
field present, or a pii/secret-class detector hit in an event routed
there). Sink rules apply to
every such sink. Remediation is prioritized: secrets > card/IBAN >
third-party PII / not-allowed fields > entropy > field policy > routing >
undeclared fields > retention/encryption > access controls > sampling >
freshness > policy/waiver/schema hygiene.

Verdict: any unwaived failure → `FAIL`; else any waived failure →
`PASS_WITH_WAIVERS`; else any warning → `PASS_WITH_WARNINGS`; else
`PASS`. Exit codes: 0 = clean PASS only, 1 = any other verdict,
2 = input/usage error.

## Policy, hard floors, waivers, allowlist

Policy merges external (`--policy`) over embedded over defaults; unknown
policy fields are rejected without echoing their names. Hard floors
(clamped + `policy-weakening` failure when attempted):
`max_export_age_hours` ≤ 720, `future_tolerance_minutes` ≤ 1440,
`min_sampling_fraction` ≥ 0.01, `small_sample_warn_below` ≥ 10,
`max_pii_retention_days` ≤ 365, `max_mask_visible_chars` ≤ 4,
`max_geo_decimals` ≤ 3, `entropy_min_length` ≥ 16,
`entropy_min_bits_per_char` ≥ 3.5, `waiver_max_days` ≤ 180,
`declared_tolerance` ≤ 0.01. Defaults are stricter (see
`templates/policy-template.json`).

Waivers live in policy: `rule`, `subject_type`
(`event|sink|field|export`), `subject_id`, `requester`, `approver`,
`reason`, `expires_at`. The reason must be substantive (≥40 chars, ≥8
words, filler rejected); approver must differ from requester under
strong Unicode-aware folding: accents/case stripped, common
Cyrillic/Greek homoglyphs folded, order-insensitive token sets
(`Smith, Alice` = `Alice Smith`), suffix/prefix stripping (`Jr`, `Dr`),
single-token subset (`Bob` cannot approve `Bob Jones`), concatenated
initial+surname (`asmith`), surname-initial (`Alice S.`) and
first-initial (`A. Smith`) forms, bounded 2-char nickname prefixes
(`Al`/`Alice`); `Ann` vs `Anna` remain distinct. Expiry must be within
`waiver_max_days`. Integrity findings, secret leaks,
schema/empty/policy-weakening, sensitive-field-misclassification, and
secret-to-third-party-sink findings can never be waived — a waiver
targeting one is itself `waiver-invalid`. Expired waivers warn and do
not apply.

Allowlist entries live in policy: `value_sha256` (lowercase sha256 hex
of the normalized value — raw values are rejected by format and by
unknown-field checks), `detector`, `reason` (substantive), `approver`,
`expires_at` (same expiry cap). Secret-class detectors can never be
allowlisted. Expired entries warn and do not suppress. Suppressed hits
are counted in metrics, excluded from declared-summary recomputation,
and always produce an `allowlist-suppressed` warning: suppression —
payment-card/IBAN included — never yields a clean PASS.

## Masked report and fingerprint

`--masked` pseudonymizes event/sink/field identifiers, `origin`, and
`generated_at` (salted `masked-<12 hex>`), including dotted and
repr-escaped forms, longest-first. Structural keys and enum values
(`verdict`, `rule`, `severity`, …) are never rewritten, even if an
identifier equals a structural word. The masked fingerprint is salted
so candidate exports cannot be confirmed against it.

`fingerprint` is a canonical sha256 over the export plus attempted and
effective policy: object keys sorted, **only known entity lists**
(events, sinks, field_policies, waivers, allowlist) order-insensitive —
a nested list-of-dicts inside field values keeps its order, so
reordering it changes the fingerprint — integral floats normalized.
Attempted (pre-clamp) policy is included so a weakening attempt cannot
collide with compliance. The `fingerprint` command refuses a garbage
export (schema-invalid top level or policy) with exit 2 instead of
hashing it.

## Input hardening

Files over 5 MB, duplicate JSON keys, NaN/Infinity (including `1e999`),
integers over 19 digits, nesting over 100 levels, lone surrogates, and
invalid UTF-8 are clean exit-2 input errors. Integers up to 19 digits
are accepted so a numeric payment card becomes a finding, not an input
error. Entity/string/node caps bound the work; every detector pattern
is bounded with substring pre-checks, so hostile strings cannot hang
the scan; hostile magnitudes are schema findings or input errors, never
tracebacks. Booleans are not numbers anywhere.

## Limitations

- Detection is pattern+validation based, not semantic: names, addresses,
  free-text identifiers, obfuscated/encoded PII (base64 blobs, reversed
  strings, spaced-out digits beyond card grouping), and PII split across
  fields will be missed. A clean PASS means "no detector fired on the
  sampled export", not "no PII exists".
- Phone coverage is E.164, `00`-prefixed, and NANP formatting; national
  formats without `+`/`00` outside NANP are not flagged in text
  (deliberate false-positive control). Reserved-domain emails and
  fictional 555-01xx numbers are exempt in text, but a value in an
  email/phone-named field is still treated as PII.
- Credential false-positive controls have a cost: a real password that
  is a plain hyphenated English phrase (`correct-horse-battery`) or a
  bearer token that is a single lowercase alpha word will not flag as an
  assignment/auth header. A sensitively-named field still catches the
  value; free-text messages rely on the other detectors.
- Tokenize shape verification trusts opaque mixed-class tokens ≥24
  chars: a raw API token stored in a `tokenize` field is
  indistinguishable from a token reference.
- Public-IPv4 warnings can fire on version strings (`1.2.3.4`); IPv6
  addresses are not detected.
- Geo pairs are indistinguishable from other precise decimal pairs;
  raise `max_geo_decimals` (hard cap 3) only if your logs legitimately
  carry 3-decimal pairs.
- The export is trusted for sink attributes (encryption, DPA, retention)
  and field classifications; the gate checks consistency and observed
  content, not the underlying infrastructure.
- Sampling honesty depends on the exporter declaring the true window
  total; reconciliation catches internal inconsistency, not a lying
  denominator.
- Value fingerprints are per-run salted and not comparable across runs;
  use the allowlist hash (sha256 of the normalized value) for durable
  false-positive records.
