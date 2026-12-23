---
name: secrets-rotation-expiry-guard
description: Gate a secrets inventory offline over a normalized, metadata-only JSON export — secret values are rejected outright (value-like fields incl. normalized variants like secret-value/apiKey/passwd, and credential-shaped strings, key names and ids incl. JWTs (padded segments, alg=none empty signature), Bearer/Basic tokens, Stripe/GitHub-PAT/GitLab/Slack-webhook/Azure/PGP shapes, are unwaivable integrity failures, never printed or echoed as subject/source) — recomputing rotation due dates, overdue/expired counts and declared summaries instead of trusting them (mismatch is unwaivable), with per-tier rotation-interval/expiry-warning/unused-revoke/consumer/overlap/session policy and hard floors the export cannot weaken, named-individual ownership for high/critical, value-reuse detection via fingerprint_ref (same or prefix-related/truncated fingerprint across distinct secrets or across prod/non-prod is integrity), shared-environment and dangling-consumer checks, privileged-scope blast radius, human-access MFA/approval, storage-class exposure (repo/chat/email integrity), encryption/access-logging, rotation automation and evidence (verified, old version revoked within a bounded overlap, active-version cap), break-glass sealing/alarm/approval/test cadence, usage staleness and never-used revoke candidates, missing/partial evidence gates for usage/consumer/fingerprint data (zero coverage fails like below-floor coverage, never warnings-only) with honest n/N denominators and skipped-check accounting, strict schema (unknown fields, present-but-null, booleans-as-numbers, duplicate ids/JSON keys, plausibility caps, non-finite/hostile magnitudes, stale/future/empty exports never clean-PASS), audited expiring waivers (Unicode-aware self-approval folding incl. initials and homoglyphs, filler reasons rejected) that never waive integrity or export/policy machinery (stale/empty/schema-validation/policy-hard-floor) and never yield a clean PASS, a structurally masked shareable report (ids/owners/services/fingerprint refs pseudonymized with a per-report salt, structural keys uncorrupted), a canonical order-insensitive fingerprint including effective and attempted policy, and a prioritized remediation plan (overdue critical first). Offline, read-only, no API keys, no network.
version: 1.2.1
---

# Secrets Rotation & Expiry Guard

Use this skill to audit a secrets estate (API keys, tokens, passwords,
certificates, DB credentials, webhook secrets, break-glass accounts)
from a normalized, **metadata-only** JSON export (schema in
`docs/protocol.md`): it recomputes rotation due dates, overdue/expired
counts and every declared aggregate from the raw per-secret data and
decides PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL. It never
needs, accepts, or prints a secret value, never touches the network,
and never writes a file.

## The hard gate: what is never done

- **No secret values, ever.** A value-like field anywhere in the export
  or `--policy` file is `secret-value-in-export`, an unwaivable
  integrity failure; key matching is normalized (case, `-`/`_`/camelCase
  folded), so `secret-value`, `secretValue`, `apiKey`, `passwd`,
  `my_api_key`, `session_key`, `encryption_key`, `signing_key`,
  `key_material`, `raw_value` are caught, while metadata keys
  (`api_key_id`, `password_hash`, `password_last_changed`,
  `secret_id`) are not. Credential-shaped strings
  (PEM/OpenSSH/PGP private-key headers, `AKIA…`, `ghp_…`,
  `github_pat_…`, `glpat-…`, `sk-…`, Stripe `sk_live_`/`rk_live_`/
  `sk_test_`/`rk_test_`/`whsec_…` — publishable `pk_…` is not a
  secret and is not matched — `xox…`, Slack webhook URLs, `AIza…`,
  Azure connection strings / `AccountKey=…`, `user:pass@` DSNs, JWTs
  whose header decodes to an `alg` object — including `=`-padded
  segments and `alg=none` tokens with an empty/short signature — and
  `Bearer <token>` / `Basic <base64>` shapes; an alpha-only Bearer
  token is caught by length + case mix, while prose like "Bearer
  authentication is required" is not flagged) anywhere — including
  waiver reasons/approvers, JSON
  key *names*, and id/`source_system` fields — are
  `secret-value-pattern`, also integrity. Nothing matched is ever
  printed: subjects, messages, `source_system`, waiver records and
  error strings are scrubbed to `[redacted-credential]` in every
  format, masked or not, so an id that *is* a credential cannot leak
  as a finding subject. DSNs and Azure connection strings are
  redacted wholesale — scheme, host, path, account name and endpoint
  suffix included, not only the password/key part. Treat either as
  exposure: rotate and purge.
  Identity of a value is tracked only via `fingerprint_ref`
  (`sha256:<hex>`, a one-way reference).
- **No verdict on hostile or malformed input.** Exit `0` is a clean
  PASS only; `1` is FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS; `2`
  is an input/usage error: invalid JSON, duplicate keys, NaN/Infinity
  (including `1e999`), nesting over 100 levels, lone surrogates,
  invalid UTF-8, input over 5 MB, hostile integer magnitudes,
  missing/naive `generated_at`, naive `--now` — always a clean error,
  never a traceback.
- **Unknown or missing data fails closed.** An unknown field anywhere,
  a wrong type (booleans are not numbers), or a present-but-null
  object/list is a FAIL finding (`schema-validation`); only named
  nullable fields may be `null` (listed in `docs/protocol.md`).
  Duplicate secret/service ids keep the first copy and fail. Consumers
  referencing unexported services fail (`dangling-consumer`). An empty
  inventory FAILs (`empty-export`); a stale or future-dated export
  FAILs. Missing evidence never earns a clean PASS: *zero* usage,
  consumer, or `fingerprint_ref` coverage FAILs (`missing-*-evidence`
  at error severity) — deleting all evidence is never better than
  deleting most of it — and *partial* coverage below the policy floors
  (default 90%, hard floor 50%) FAILs as `partial-*-evidence`;
  coverage at/above the floor with gaps warns. (Rule ids are retained
  for waiver/back-compat; titles/messages state which case fired.)
  Skipped checks are counted, and every evidence rate ships its n/N
  denominator.
  Break-glass secrets are exempt from all three evidence
  denominators — usage, consumer and fingerprint alike (they should
  have neither standing use nor standing consumers; value reuse is
  still checked whenever a `fingerprint_ref` is present).
- **Declared aggregates are cross-checked, never trusted.** Overdue
  and expired counts, totals, and by-tier/by-environment counts are
  recomputed; a `declared_summary` that disagrees is
  `declared-summary-mismatch`, unwaivable. Each secret's
  `declared_next_rotation_due` is recomputed from
  `last_rotated_at` (or `created_at`) + `rotation_interval_days`;
  disagreement is `declared-due-mismatch`, unwaivable; absent/null on
  an active secret warns (`missing-declared-due`) and is counted as a
  skipped cross-check, never silently clean. No declared
  summary at all warns (`missing-declared-summary`) — aggregation is
  then unverified.
- **Rotation is judged per tier, with boundaries stated.** Interval
  above the policy maximum for the tier fails; exactly at the maximum
  passes. Overdue is `now > due` (exactly at due is due-soon, not
  overdue); due-soon warns inside `due_soon_warn_days`. Never-rotated
  secrets are aged from creation and escalate to error for high/
  critical once past due. Manual rotation fails for critical prod,
  warns for high prod; `none` fails for high+. Rotation evidence must
  show the last rotation verified and the old version revoked within a
  bounded overlap window (exactly at the window passes; still active
  beyond it fails, inside it warns); more active versions than the
  policy cap (default and hard cap 2) fails.
- **Expiry is a hard date.** Date-only `expires_at` means end of that
  day UTC; expiry today is expiring-soon, yesterday is expired, and
  the exact expiry instant is expired. Expired prod high/critical is
  integrity-level (unwaivable). Expiring inside the per-tier warn
  window warns (error for critical prod). Kinds that must expire
  (private keys, certificates, SSH/signing keys) fail/warn without an
  expiry; high/critical prod secrets without expiry warn.
- **Reuse and sharing couple blast radii.** The same `fingerprint_ref`
  on distinct secrets is `reused-secret-value`, unwaivable (warning
  only if every copy is revoked) — including prefix-related refs, so
  truncating one copy to its first 16+ hex chars or padding the other
  does not evade detection (case-normalized); the same fingerprint in prod and
  non-prod additionally fails as `shared-environment`, as do
  `environment: "shared"`, a prod secret consumed by a non-prod
  service, and a non-prod secret consumed by prod. Consumer count
  above the per-tier cap fails; privileged scopes (admin/root/iam/
  payment/impersonate/…) on low-tier secrets fail as tier
  understatement, and high-privilege scopes shared across consumers or
  multiple admin consumers of a critical secret fail/warn by context.
- **Ownership and human access are personal.** High/critical secrets
  require a named-individual owner — teams, placeholders (`TBD`,
  `admin`, `security team`), bare handles (including digit-bearing
  names like `Dana123 Levi`) and email addresses fail;
  medium/low warn. Human/mixed principals need exported
  `human_access` controls: MFA off fails for high/prod, approval off
  fails for critical (warns high), session lifetime above the per-tier
  cap warns. `human_access` on a machine principal, human consumers
  under a machine principal, and password-kind machine credentials are
  flagged as inconsistencies/smells.
- **Storage class is exposure.** `repo`/`chat`/`email` storage is
  integrity (treat as exposed); `spreadsheet`/`wiki`/`ticket` fails;
  `env_file` fails for high prod and warns otherwise; unclassified
  `other` warns. Not encrypted at rest fails for prod/high; access
  logging off fails for high prod.
- **Unused live credentials are pure risk.** Idle beyond the per-tier
  `unused_revoke_days` window (exactly at the window passes) is a
  revoke candidate; never-used past the grace period likewise;
  `last_used_at`/`use_count_30d` contradictions warn. A revoked secret
  still listing consumers fails; use after revocation is integrity —
  a revoked value was used, so a copy exists somewhere.
- **Break-glass is sealed, alarmed, approved, and tested.** A non-null
  `break_glass` object must show sealed + alarm + approval, and a test
  inside the cadence (default 90d, hard cap 180d; exactly at cadence
  passes; never tested fails). Standing consumers on a break-glass
  secret warn.
- **Policy cannot weaken the gate — pin it with `--policy`.** An
  embedded policy is exporter-controlled; pin real thresholds in a
  `--policy` file the exporter cannot edit, and pin `"waivers": []`
  explicitly (fields absent from the file merge in from the embedded
  policy; tier dicts merge per tier). Every report names its
  `policy_source`. Hard bounds clamp weakening attempts and FAIL
  (`policy-hard-floor`): critical rotation ≤ 90d (high ≤ 180, medium
  ≤ 365, low ≤ 730), consumer caps, overlap caps, session caps,
  evidence rates ≥ 0.5, waiver duration ≤ 90d, export age ≤ 168h,
  active versions ≤ 2, break-glass cadence ≤ 180d, expiry-warn floors,
  unused windows, due-soon floor, and more (full table in
  `docs/protocol.md`). Unknown policy fields/tiers are rejected, and
  in masked mode their names are never echoed. **Defaults vs hard
  floors:** defaults are stricter than the floors (critical rotation
  default 30d vs hard max 90d; evidence default 90% vs hard floor
  50%), and a policy may relax a default down to its floor without a
  `policy-hard-floor` finding — only crossing the floor clamps and
  FAILs. That gap is exactly why thresholds worth enforcing belong in
  a pinned `--policy` file, not the embedded policy.
- **Waivers are audited and never clean.** A waiver is scoped to
  rule + secret (or global with `secret_id: null`), needs a
  named-individual approver who is not the owner — checked with
  Unicode-aware folding (accents, case, Cyrillic/Greek homoglyphs,
  `Surname, First`, initials like `D. Levi`, common nicknames;
  `Ann` ≠ `Anna`) — a substantive reason (≥40 chars, ≥6 words, not
  filler/repetition), and a bounded, unexpired window. Integrity
  findings (values in export, reuse, declared mismatches, expired
  prod high+, exposed storage, use-after-revocation) can never be
  waived, and neither can the export/policy machinery itself —
  `schema-validation`, `empty-export`, `stale-export`,
  `future-export`, `policy-hard-floor`, `policy-validation` and the
  `waiver-*` rules are non-waivable; a global waiver cannot
  manufacture evidence the export does not contain, and attempts are
  rejected as `waiver-invalid`. The evidence rules
  (`missing-*-evidence` / `partial-*-evidence`, including
  zero-coverage errors) are *deliberately* waivable — that is an
  explicit design decision, not an oversight: missing evidence may be
  accepted only through an audited waiver (named independent
  approver, substantive reason, bounded window), which yields
  PASS_WITH_WAIVERS, never a clean PASS, and the skipped checks stay
  in the report. A waived finding yields PASS_WITH_WAIVERS, never PASS;
  expired/invalid/self-approved waivers FAIL; unused waivers warn.
- **Masked reports are shareable.** `--masked` pseudonymizes secret
  ids, owners, service ids, fingerprint refs, approvers, source
  system and unknown field names (including dotted and escaped forms)
  with a per-report salt, replaces the fingerprint, and never corrupts
  structural keys or vocabulary. The canonical fingerprint is
  order-insensitive (secrets, services, consumers, scopes, waivers)
  and binds effective *and* attempted policy, so a weakening attempt
  changes it even though it is clamped.

## Workflow

1. Export metadata only (see `templates/export-template.json`); never
   include values — use `fingerprint_ref` for reuse detection.
2. Pin policy in a file the exporter cannot edit
   (`templates/policy-template.json`), including `"waivers": []`.
3. Run the gate in CI (`templates/ci-workflow.yml`) and on a schedule;
   exit 0 is the only clean pass. `--now` pins evaluation time for
   reproducible runs (examples/templates are dated 2026-12-20 and pass
   with `--now 2026-12-20T12:00:00Z`).
4. Work the remediation plan top-down: integrity and overdue critical
   first, with days overdue stated. Share `--masked --format json`
   outside the team.
5. `explain <rule>` documents any rule; `fingerprint` prints the
   canonical fingerprint for change detection between exports.

## Honest limits

The gate judges the export, not the vault: a secret missing from the
export is invisible, `fingerprint_ref` reuse detection is only as good
as the exporter's one-way fingerprinting, and usage/consumer/fingerprint evidence
is exporter-reported (coverage-gated, not independently verified).
Credential-pattern scanning catches common shapes, not every possible
secret format — the real control is an exporter that cannot emit
values. Timestamps are trusted to the extent they are mutually
consistent; inconsistency is flagged, but a uniformly wrong clock is
not detectable offline.
