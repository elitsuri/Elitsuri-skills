---
name: log-pii-redaction-leak-guard
description: Gate log/analytics exports offline before PII and secrets reach third-party sinks or long retention — scan messages, every nested string/numeric field, object keys and metadata (origin, generated_at, event/sink ids, sink region/consent/access-controls) with bounded, linear-time validating detectors (email with reserved-domain/scp false-positive controls, phone incl. 00-prefix with fictional-number controls, Luhn+issuer payment cards incl. numeric and dot/slash/newline grouping, mod-97 IBANs any case, SSN, public IPv4 as warning, JWTs whose header decodes to an alg, AWS/generic API keys incl. whsec_/rk_live_/SendGrid/Slack+Discord webhooks/Twilio SK, Bearer/Token/ApiKey/Basic auth with token-shape controls, PEM private keys any case, credentials in URL query/userinfo/connection strings/JSON or plain assignments, precise geo coordinates incl. string siblings and single labels, high-entropy tokens with documented false-positive controls), never printing a found value anywhere (only detector, field path, subject id, count and a salted hash fingerprint; exporter strings matching a detector are pseudonymized and flagged), enforce per-field classification/redaction policy plus a sensitive-name lexicon (password/token/ssn/email/... classified below implied sensitivity fails, raw values in sensitively-named fields leak regardless of declared class unless hash/tokenize/mask shape verifies, undeclared fields fail closed, unsalted hash fails, mask/truncate visibility capped), recompute declared leak/coverage summary from raw events (mismatch is an unwaivable integrity failure, partial summary warns), gate sinks (third-party PII without DPA/substantive consent basis, secrets to third-party sinks, excess retention, unencrypted or access-control-free PII sinks, undeclared routes, receives_pii mismatch), sampling honesty (counts reconciled within tight tolerance, thin samples never clean-PASS, honest n/N denominators), hash-only false-positive allowlist that can never suppress secret-class detectors or yield a clean PASS, policy hard floors the export cannot weaken, audited expiring waivers with strong self-approval folding that never waive integrity/secret findings, strict schema (unknown fields, present-but-null, booleans-as-numbers, duplicate ids/JSON keys, NaN/Infinity, hostile magnitudes as clean exit 2, stale/future/empty never clean PASS), masked shareable report, canonical fingerprint (entity lists order-insensitive, nested field values order-sensitive, garbage exports refused), skipped-check accounting and a prioritized remediation plan. Offline, read-only, no API keys, no network.
version: 1.1.1
---

# Log PII Redaction Leak Guard

Use this skill before log/analytics data leaves your boundary (third-party
analytics, support tooling, long-retention storage) or after a redaction
change: given a normalized JSON export of sampled log events, per-field
redaction policies, and destination sinks (schema in `docs/protocol.md`),
it scans every message and nested string field, recomputes every declared
aggregate from the raw events, and decides PASS / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS / FAIL. It never touches the network and never writes
a file.

## The hard gate: what is never done

- **A found value is never printed.** Not in the text report, not in JSON,
  not on stderr, not masked, not partially, and not via CLI argument
  errors. Findings carry only detector type, field path, subject id,
  count, and a per-run salted hash fingerprint for dedup. Scanning covers
  messages, nested field values (string and numeric), every object key,
  and metadata (`origin`, `generated_at`, event/sink ids, sink
  region/consent-basis/access-controls, field-policy names): any such
  exporter string matching a detector is pseudonymized before printing
  and flagged as a leak. `generated_at` is echoed only when it is a valid
  timestamp. Unknown field names / invalid enum values are never echoed,
  because an exporter-controlled string can itself be the leaked secret.
- **No verdict on hostile or malformed input.** Exit `0` is a clean PASS
  only; `1` is FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS; `2` is an
  input/usage error: invalid JSON, duplicate keys, NaN/Infinity
  (including `1e999`), nesting over 100 levels, lone surrogates, invalid
  UTF-8, input over 5 MB, hostile integer magnitudes — always a clean
  error, never a traceback.
- **Unknown or missing data fails closed.** An unknown field anywhere, a
  wrong type (booleans are not numbers), or a present-but-null outside the
  named nullable list is a FAIL finding. Duplicate event/sink/field-policy
  ids fail. An export with no events, sinks, or field policies FAILs:
  empty proves nothing. An event field with no declared policy (and no
  declared ancestor) fails by default; policy may downgrade it to a
  warning, never to a silent allow.
- **Secrets are integrity-class.** API/cloud keys (incl. `whsec_`,
  `rk_live_`, SendGrid `SG.`, Slack/Discord webhook URLs, Twilio `SK`+hex,
  AWS secret-access-key context), JWTs, auth headers
  (Bearer/Token/ApiKey/Basic), PEM private keys (any case), and
  credentials in URLs, connection strings (incl. empty-user
  `redis://:pass@…`), or plain/JSON assignments can never be waived and
  never allowlisted. Payment cards (Luhn + issuer prefix; numeric values
  and space/dash/dot/slash/newline grouping) and IBANs (mod-97 + known
  country length, any case) are critical. Detectors validate and carry
  false-positive controls, so a Luhn-invalid card, a bad-checksum IBAN, a
  JWT-shaped non-JWT, a date, a plain numeric id, a reserved-domain email
  (`example.com/.org/.net`, `.example/.test/.invalid`), a fictional
  555-01xx number, an scp-like `git@github.com:org/repo`, a status phrase
  (`Bearer authentication failed`, `password: policy-violation`), a
  Kubernetes pod name, or a dated file path is not flagged. All patterns
  are bounded with substring pre-checks: hostile 100k-char strings scan
  in linear-ish time (timing regression-tested).
- **Declared aggregates are cross-checked, never trusted.** Leak counts
  and redaction coverage are recomputed from raw events and field
  policies; a `declared_summary` that disagrees is an unwaivable
  integrity failure, and a partial summary (missing fields, including
  `{}`) warns with the skipped fields counted — it never evades the
  cross-check into a clean PASS. A sink declaring `receives_pii: false`
  while PII/secret content is observed routed to it is likewise
  integrity-class.
- **Sampling honesty.** `sampled_events` must reconcile with the exported
  events and `sampling_rate` with sampled/total within
  max(0.001 absolute, 2% relative) (mismatch = integrity).
  Below `min_sampling_fraction` the verdict cannot be a clean PASS —
  absence of leaks in a sliver proves little. Every rate ships its n/N
  denominator.
- **Field policy is enforced, not decorative.** A sensitive-name lexicon
  (password/secret/token/session/api_key/credential/cvv/… = secret;
  email/phone/ssn/card/iban/address/… = pii; metadata names like
  `token_count` excluded) overrides declared classification: a
  secret-implied name classified as anything but `secret` fails
  unwaivably, a pii-implied name classified public/internal fails when
  unredacted and warns otherwise. A raw value in a sensitively-named
  field is a leak regardless of declared class unless the declared
  redaction shape verifies (hash = digest-shaped hex/base64/bcrypt/
  argon2, tokenize = token reference, mask = masked form, truncate =
  within the visibility cap); shape mismatch is its own failure. A
  pii/secret field with redaction `none` fails; a secret with
  `truncate`/`mask` fails; hash redaction of a sensitive field must
  declare salted or keyed hashing; mask and truncate visibility are
  capped; a field with `allowed_in_logs: false` must use `drop` and must
  not appear in any event.
- **Sinks are gated.** PII reaching a third-party sink without a declared
  DPA or a substantive consent/legal basis (a one-character basis does not
  count) fails; secret-class content routed to a third-party sink fails
  unwaivably, DPA or not; PII retention beyond
  `max_pii_retention_days`, unencrypted PII sinks, and PII sinks with no
  substantive access controls fail; events routed to undeclared sinks
  fail.
- **Allowlist is hash-only.** Entries carry the sha256 of the normalized
  value, detector, substantive reason, approver, and expiry. Raw values
  are rejected, expired entries do not suppress, secret-class detectors
  can never be suppressed, and any suppression (card/IBAN included) is
  audited with a warning — it never yields a clean PASS.
- **Hard floors cannot be weakened.** Embedded or external policy values
  that weaken a floor (retention cap, mask visibility, geo precision,
  sampling floor, entropy thresholds, waiver expiry, export freshness)
  are clamped and the gate fails with `policy-weakening`.
- **Waivers are audited.** Exact rule + typed subject, substantive reason
  (filler rejected), approver different from requester under strong
  Unicode-aware folding: order-insensitive token sets (`Smith, Alice`),
  suffix stripping (`Alice Smith Jr`), single-token subset (`Bob` cannot
  approve `Bob Jones`), concatenated initial+surname (`asmith`),
  surname-initial (`Alice S.`) and first-initial (`A. Smith`) forms,
  bounded nickname prefixes, accents and common homoglyphs. Expiry
  capped. Integrity, secret, misclassification, and
  secret-to-third-party findings can never be waived; a waived run is
  `PASS_WITH_WAIVERS`, never a clean PASS.

## Usage

```bash
python3 scripts/log_pii_guard.py check export.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
python3 scripts/log_pii_guard.py check export.json --format json --masked
python3 scripts/log_pii_guard.py fingerprint export.json
python3 scripts/log_pii_guard.py template > export.json   # passes check
python3 scripts/log_pii_guard.py explain secret-leak
```

Pin policy with `--policy` for a real gate: an embedded policy is
exporter-controlled, and fields absent from the policy file merge in from
the embedded one — pin `"waivers": []` and `"allowlist": []` explicitly.

Full schema, detector catalog with false-positive controls, rule catalog,
hard floors, and limitations: `docs/protocol.md`.
