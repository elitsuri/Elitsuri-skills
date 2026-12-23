# Secrets Rotation & Expiry Guard — Protocol

Offline gate over a normalized, **metadata-only** JSON export of a
secrets inventory. The export must never contain a secret value; see
"Value rejection" below. The tool is read-only, stdlib-only, and makes
no network calls.

## Exit codes and verdicts

| Exit | Meaning |
|---|---|
| 0 | Clean `PASS` only — no findings at all |
| 1 | `FAIL`, `PASS_WITH_WARNINGS`, or `PASS_WITH_WAIVERS` |
| 2 | Input/usage error (never a traceback) |

Verdict precedence: any unwaived error → `FAIL`; else any waived
finding → `PASS_WITH_WAIVERS`; else any unwaived warning →
`PASS_WITH_WARNINGS`; else `PASS`. Waived findings never yield a clean
PASS. Input errors (exit 2): invalid JSON, duplicate object keys,
NaN/Infinity constants or overflow floats (`1e999`), integers over 19
digits, nesting over 100 levels, lone surrogates, invalid UTF-8, input
over 5 MB, missing/naive/date-only `generated_at`, naive `--now`,
unreadable files, non-object export/policy.

Evaluation time is `--now` (default: current time). Freshness, ages,
overdue and expiry are computed against evaluation time, so re-running
an old export correctly reports it stale/overdue. Examples and the
export template are dated 2026-12-20 and are evaluated with
`--now 2026-12-20T12:00:00Z` in the docs/tests.

## Export schema

Unknown fields anywhere are `schema-validation` FAIL findings.
Present-but-null is allowed only for the named nullable fields:
`fingerprint_ref`, `last_rotated_at`, `declared_next_rotation_due`,
`expires_at`, `revoked_at`, `usage`, `human_access`,
`rotation_evidence`, `break_glass`, `declared_summary`,
`usage.last_used_at`, `break_glass.last_tested_at`, and waiver
`secret_id`. Booleans are not numbers. Caps: 10,000 secrets/services,
1,000 consumers per secret, 64 scopes, 512-char strings,
`rotation_interval_days` in [1, 3650], `active_version_count` in
[0, 100].

### Top level

| Field | Type | Notes |
|---|---|---|
| `generated_at` | datetime with offset | required; stale/future checked |
| `source_system` | string | exporter provenance; masked in shareable reports |
| `services` | list | every consuming service (see below) |
| `secrets` | list | the inventory |
| `declared_summary` | object or null | cross-checked, never trusted |
| `policy` | object | embedded policy (prefer pinning with `--policy`) |

### `services[]`

`service_id` (unique string), `environment`
(`prod|staging|dev|test|shared`). Consumer environment checks resolve
through this list; unlisted consumers are `dangling-consumer`.

### `secrets[]`

| Field | Type | Checked as |
|---|---|---|
| `secret_id` | string, unique | identity; duplicates keep first copy and fail |
| `fingerprint_ref` | `sha256:<16–128 hex>` or null | one-way value identity for reuse detection; null = missing evidence |
| `kind` | `api_key|password|token|private_key|certificate|client_secret|webhook_secret|db_credential|signing_key|encryption_key|ssh_key|other` | expiry-required kinds; password+machine smell |
| `sensitivity` | `low|medium|high|critical` | drives every per-tier policy |
| `environment` | as services | `shared` and cross-env consumption fail |
| `status` | `active|disabled|revoked` | revoked/disabled semantics below |
| `owner` | string | named individual required for high/critical |
| `created_at` | datetime with offset | age base when never rotated |
| `last_rotated_at` | datetime or null | rotation base; null = never rotated |
| `rotation_interval_days` | int | vs per-tier policy maximum |
| `declared_next_rotation_due` | date/datetime or null | recomputed; mismatch is integrity; absent/null on an active secret warns (`missing-declared-due`) + skipped cross-check |
| `expires_at` | date/datetime or null | date-only = end of that day UTC |
| `revoked_at` | datetime or null | required iff `status=revoked` |
| `usage` | object or null | null = no usage evidence |
| `consumers` | list | blast radius + environment checks |
| `scopes` | list of scope enums | privileged-scope checks |
| `principal_type` | `machine|human|mixed` | human-access requirements |
| `human_access` | object or null | required for human/mixed; must be null for machine |
| `storage_class` | `vault|kms|hsm|secrets_manager|env_file|repo|chat|spreadsheet|wiki|ticket|email|other` | exposure classes |
| `encrypted_at_rest` | bool | |
| `access_logging` | bool | |
| `rotation_mode` | `auto|manual|none` | |
| `rotation_evidence` | object or null | required after a rotation; must be null before the first |
| `active_version_count` | int | cap + consistency |
| `break_glass` | object or null | non-null = break-glass secret |

`usage`: `last_used_at` (datetime or null), `use_count_30d` (int ≥ 0).
Null `last_used_at` with `use_count_30d: 0` inside a present `usage`
object means *never used*; a null `usage` object means *no evidence* —
the two are never conflated.

`consumers[]`: `service_id`, `access_level` (`read|write|admin`),
`principal_type` (`machine|human`).

`scopes` values: `read, write, delete, admin, payment, billing, iam,
root, deploy, sign, decrypt, encrypt, export, impersonate, webhook,
other`. Privileged: `delete, admin, payment, billing, iam, root,
impersonate, export`. High-privilege: `admin, root, iam, payment,
impersonate`.

`human_access`: `mfa_enabled`, `approval_required` (bools),
`max_session_hours` (number in (0, 720]).

`rotation_evidence`: `verified`, `old_version_revoked` (bools),
`overlap_window_days` (int ≥ 0).

`break_glass`: `sealed`, `alarm_enabled`, `approval_required` (bools),
`last_tested_at` (datetime or null).

### `declared_summary`

Optional fields, each cross-checked when present:
`total_secrets`, `active_secrets`, `overdue_count`, `expired_count`
(ints), `by_tier` (tier → int), `by_environment` (env → int).
Overdue/expired recomputation counts **active** secrets only. Absent
or null summary warns (`missing-declared-summary`) and is recorded as a
skipped check.

## Value rejection (metadata only)

Any key named like a value — `value`, `secret_value`, `plaintext`,
`password`, `token`, `api_key`, `private_key`, `connection_string`,
`dsn`, `access_token`, `session_key`, `encryption_key`,
`signing_key`, `key_material`, `raw_value`, `account_key`, … (full
list in the source) — anywhere in the
export or the `--policy` file, at any depth, is
`secret-value-in-export`: unwaivable integrity, and the value is never
recorded or printed in any format, masked or not. Key matching is
normalized — case, `-`/`_`/`.` separators and camelCase are folded —
so `secret-value`, `secretValue`, `apiKey`, `passwd`, `passWord`,
`my_api_key`, `my_session_key` and `clientSecret` are caught, while
metadata keys about a value (`api_key_id`, `password_hash`,
`password_policy`, `password_last_changed`, `secret_id`,
`fingerprint_ref`, and every other schema key) are not
value-like (they may still be unknown-field schema failures).

Credential-shaped strings anywhere are `secret-value-pattern`, also
integrity and never printed:

- PEM/OpenSSH/PGP private-key headers (`-----BEGIN … PRIVATE KEY
  BLOCK-----` included);
- AWS `AKIA…` ids, `ghp_/gho_/…` and `github_pat_…` tokens,
  `glpat-…`, `sk-…`, Stripe `sk_live_/rk_live_/sk_test_/rk_test_`
  and `whsec_…` (publishable `pk_…` keys are not secrets and are not
  matched), Slack `xox…` tokens and `hooks.slack.com/services/…`
  webhook URLs (the whole URL is the credential), Google `AIza…`;
- Azure connection strings (`DefaultEndpointsProtocol=…;
  AccountKey=…`) and bare `AccountKey=`/`SharedAccessKey=`
  assignments — redacted wholesale, account name and endpoint suffix
  included;
- `scheme://user:pass@host/path` DSNs — redacted wholesale, scheme,
  host and path included, so topology does not leak either;
- JWTs — three base64url segments whose header decodes to a JSON
  object with `alg`; segments may carry `=` padding and the signature
  segment may be short or empty (`alg=none` tokens end in a bare dot);
- `Bearer <token>`: ≥16 chars with a digit/token punctuation, or
  alpha-only by length + case mix (≥16 chars with at least two upper-
  and two lower-case letters, or ≥32 alpha chars in any case) — prose
  like "Bearer authentication is required" is not flagged;
- `Basic <base64>`: decodes to printable `user:password`, or ≥16
  base64-alphabet chars with a digit, `+`/`/`/`=`, or a strong case
  mix — "Basic authentication is required" is not flagged.

This includes waiver reasons and approvers, owners, `source_system`,
JSON key *names* (a
credential used as a field name is integrity, not a waivable schema
finding, and the name is not echoed), and id fields. Enforcement is
central: finding subjects/messages/details, `source_system`, waiver
records, remediation and CLI error strings are scrubbed to
`[redacted-credential]` in text, JSON and Markdown, masked or not —
an id that *is* a credential cannot leak as a finding subject. The
only value identity allowed is `fingerprint_ref`, a one-way hash
reference the exporter computes without emitting the value.

## Check semantics and boundaries

- **Rotation due** = (`last_rotated_at` or `created_at`) +
  `rotation_interval_days`. Overdue iff `now > due` (exactly at due =
  due-soon). Due-soon iff `due - now ≤ due_soon_warn_days`.
  Interval exactly at the per-tier policy maximum passes; one day over
  fails. Never-rotated active secrets warn, escalating to error for
  high/critical once past due. Declared due dates compare by calendar
  date (date-only) or within 1 day (datetime); beyond that, integrity
  mismatch. Absent/null `declared_next_rotation_due` on an active
  secret warns (`missing-declared-due`) and counts as a skipped
  `declared-due` cross-check.
- **Expiry**: date-only `expires_at` is end-of-day UTC (expiry today
  is not yet expired; yesterday is). Datetime expiry at exactly `now`
  is expired. Expired prod high/critical findings are integrity-level
  and unwaivable; other expired actives are errors. Expiring within
  the per-tier warn window warns (error: critical prod).
  `private_key|certificate|ssh_key|signing_key` without expiry:
  error high+, warning otherwise. Other high/critical prod secrets
  without expiry warn.
- **Usage**: idle = `now - last_used_at`; revoke candidate iff idle >
  per-tier `unused_revoke_days` (exactly at the window passes).
  Never-used iff usage present, `last_used_at` null, count 0, and age
  > `never_used_grace_days`. Severity error for high/critical prod,
  warning otherwise. Count/last-used contradictions warn.
- **Evidence gates**: usage, consumer and fingerprint evidence are
  measured over the same eligible set — active, non-break-glass
  secrets (break-glass is exempt from all three denominators; value
  reuse is still checked whenever a break-glass `fingerprint_ref` is
  present). Zero coverage **fails** (`missing-*-evidence` at error
  severity, + skipped accounting) — deleting all evidence is never
  better than deleting most of it, for any tier/environment mix.
  Nonzero coverage below the policy floor (default 0.9, hard floor
  0.5) fails as `partial-*-evidence`; coverage at/above the floor with
  gaps warns (`missing-*-evidence` at warning severity). Rule ids are
  retained from earlier versions for waiver/back-compat; titles and
  messages state which case fired (`missing` = none, or gaps above
  the floor; `partial` = nonzero but below the floor). Denominators
  are always reported as n/N. **Waivability is deliberate:** the six
  evidence rules (`missing-*-evidence`, `partial-*-evidence`,
  including zero-coverage errors) are waivable by explicit design —
  missing evidence may be accepted only through an audited waiver
  (see Waivers), never silently and never to a clean PASS.
- **Consumers/blast radius**: count above per-tier `max_consumers`
  fails (exactly at cap passes). Prod secret with a non-prod consumer,
  non-prod secret with a prod consumer, `environment: "shared"`
  (error high+, warning otherwise), and identical or prefix-related
  `fingerprint_ref` across prod/non-prod are `shared-environment`.
  Same fingerprint on distinct secrets is `reused-secret-value`
  integrity (warning only when every copy is revoked), compared
  case-insensitively — including prefix-related refs: if one
  normalized hex ref (≥16 chars by schema) is a strict prefix of
  another distinct secret's ref, truncating one copy or padding the
  other does not evade detection; the overlap length is reported,
  never the ref itself. Distinct same-length refs that merely share
  a common prefix are not reuse.
  Privileged scopes on low tier fail; high-privilege on medium warns;
  high-privilege shared across >1 consumer errors for high/critical
  prod, warns otherwise; >1 admin consumer of a critical secret
  errors.
- **Owner**: named individual = ≥2 name tokens, no placeholder/team
  words (`tbd`, `admin`, `security`, `team`, …), not an email, not all
  initials, and no digits anywhere (`Dana123 Levi` is a handle).
  Error for high/critical, warning for active medium/low. The same
  test applies to waiver approvers.
- **Human access**: human/mixed principal without `human_access`
  errors (high+) or warns; MFA off errors for high or prod; approval
  off errors for critical, warns for high; session hours above the
  per-tier cap warn. `human_access` on machine principal, human
  consumer under machine principal: inconsistency warnings.
  Password-kind + machine principal warns.
- **Storage**: `repo|chat|email` = integrity exposure;
  `spreadsheet|wiki|ticket` = error; `env_file` = error high prod,
  warning otherwise; `other` warns. Applies to active and disabled
  secrets. Not encrypted at rest: error prod/high, warning otherwise.
  Access logging off: error high prod, warning otherwise.
- **Rotation mode/evidence**: `none` errors high+, warns otherwise;
  `manual` errors critical prod, warns high prod. Rotated without
  evidence or unverified: error high+, warning otherwise. Overlap
  window above per-tier cap: error high prod, warning otherwise
  (exactly at cap passes). Old version not revoked: error once
  `now > last_rotated_at + overlap`, warning inside the window. Old
  version revoked but >1 active versions, evidence before first
  rotation, zero active versions on an active secret: inconsistency
  warnings. Active versions above cap (default/hard 2) fail.
- **Status**: revoked requires `revoked_at`, zero consumers (else
  error), zero active versions (else warning); `last_used_at` after
  `revoked_at` is integrity. Disabled with consumers warns.
  `revoked_at` set on non-revoked status, rotation before creation,
  future timestamps (beyond `future_tolerance_minutes`), expiry
  before creation, use before creation: `timestamp-inconsistency`.
- **Break-glass**: sealed/alarm/approval each required (error when
  false). `last_tested_at` null = never tested (error); older than
  `break_glass_test_interval_days` = error (exactly at cadence
  passes). Standing consumers warn. Break-glass secrets are exempt
  from the usage, consumer and fingerprint evidence denominators
  alike.
- **Inventory**: empty fails; fewer than
  `small_inventory_warn_below` (default 2) warns. Export older than
  `max_export_age_hours` fails stale; `generated_at` ahead of `now`
  beyond tolerance fails future.

## Rule catalog

| Rule | Default severity | Integrity (unwaivable) | Meaning |
|---|---|---|---|
| `secret-value-in-export` | error | yes | Secret value present in export |
| `secret-value-pattern` | error | yes | String matching a credential pattern in export |
| `schema-validation` | error | no — **non-waivable** | Schema validation failure |
| `empty-export` | error | no — **non-waivable** | Empty secrets inventory |
| `stale-export` | error | no — **non-waivable** | Export is stale |
| `future-export` | error | no — **non-waivable** | Export timestamp is in the future |
| `small-inventory` | warning | no | Very small inventory |
| `duplicate-secret-id` | error | no | Duplicate secret id |
| `duplicate-service-id` | error | no | Duplicate service id |
| `dangling-consumer` | error | no | Consumer references unknown service |
| `duplicate-consumer` | warning | no | Same service listed twice as consumer |
| `policy-hard-floor` | error | no — **non-waivable** | Policy attempts to weaken a hard floor |
| `policy-validation` | error | no — **non-waivable** | Policy validation failure |
| `waiver-invalid` | error | no — **non-waivable** | Waiver is invalid |
| `waiver-expired` | error | no — **non-waivable** | Waiver has expired |
| `waiver-self-approval` | error | no — **non-waivable** | Waiver approver is the secret owner |
| `waiver-unused` | warning | no — **non-waivable** | Waiver matches no finding |
| `declared-summary-mismatch` | error | yes | Declared summary disagrees with recomputation |
| `missing-declared-summary` | warning | no | No declared summary to cross-check |
| `reused-secret-value` | error | yes | Same or prefix-related fingerprint_ref on distinct secrets (value reuse) |
| `shared-environment` | error | no | Secret shared across prod and non-prod |
| `owner-not-named` | error | no | Owner is not a named individual |
| `rotation-interval-too-long` | error | no | Rotation interval exceeds policy maximum for tier |
| `rotation-overdue` | error | no | Rotation overdue |
| `rotation-due-soon` | warning | no | Rotation due soon |
| `never-rotated` | warning | no | Secret has never been rotated |
| `declared-due-mismatch` | error | yes | Declared next-rotation date disagrees with recomputation |
| `missing-declared-due` | warning | no | No declared next-rotation date to cross-check |
| `secret-expired` | error | no | Secret has expired |
| `secret-expiring-soon` | warning | no | Secret expires soon |
| `missing-expiry` | warning | no | No expiry set |
| `unused-secret` | warning | no | Secret unused beyond policy window (revoke candidate) |
| `never-used-secret` | warning | no | Secret never used and older than grace period |
| `missing-usage-evidence` | warning (error at zero coverage) | no | Usage evidence missing (none, or gaps above the floor) |
| `partial-usage-evidence` | error | no | Usage evidence coverage below the policy floor |
| `missing-consumer-evidence` | warning (error at zero coverage) | no | Consumer evidence missing (none, or gaps above the floor) |
| `partial-consumer-evidence` | error | no | Consumer evidence coverage below the policy floor |
| `missing-fingerprint-evidence` | warning (error at zero coverage) | no | Fingerprint evidence missing (none, or gaps above the floor) |
| `partial-fingerprint-evidence` | error | no | Fingerprint evidence coverage below the policy floor |
| `too-many-consumers` | error | no | Consumer count exceeds policy maximum for tier |
| `privileged-scope` | warning | no | Privileged scope on a broadly consumed secret |
| `scope-tier-mismatch` | error | no | Privileged scope but low sensitivity tier |
| `human-access-unprotected` | error | no | Human access without MFA/approval |
| `human-session-too-long` | warning | no | Human session lifetime exceeds policy |
| `exposed-storage` | error | yes | Secret stored in repo/chat/email |
| `weak-storage` | error | no | Secret stored in spreadsheet/wiki/ticket |
| `env-file-storage` | warning | no | Secret stored in env file |
| `not-encrypted-at-rest` | error | no | Not encrypted at rest |
| `no-access-logging` | error | no | Access logging/audit disabled |
| `rotation-not-automated` | warning | no | Rotation is manual or absent |
| `rotation-unverified` | error | no | Last rotation not verified |
| `old-version-still-active` | error | no | Old version still active beyond overlap window |
| `overlap-too-long` | warning | no | Overlap window exceeds policy maximum |
| `too-many-active-versions` | error | no | Too many simultaneously active versions |
| `version-inconsistency` | warning | no | Version metadata is inconsistent |
| `break-glass-unsealed` | error | no | Break-glass secret not sealed |
| `break-glass-no-alarm` | error | no | Break-glass access has no alarm |
| `break-glass-no-approval` | error | no | Break-glass access needs no approval |
| `break-glass-untested` | error | no | Break-glass secret not tested within cadence |
| `timestamp-inconsistency` | error | no | Timestamps are mutually inconsistent |
| `revoked-still-referenced` | error | no | Revoked secret still has consumers |
| `used-after-revocation` | error | yes | Secret used after revocation |
| `disabled-with-consumers` | warning | no | Disabled secret still has consumers |
| `kind-mismatch` | warning | no | Kind/principal combination is a smell |
| `usage-inconsistency` | warning | no | Usage fields are inconsistent |
| `principal-inconsistency` | warning | no | Principal fields are inconsistent |

Severities above are defaults; several rules escalate by tier/
environment as described in "Check semantics". Integrity findings are
unwaivable regardless of severity, and the non-waivable machinery
rules above (`schema-validation`, `empty-export`, `stale-export`,
`future-export`, `policy-hard-floor`, `policy-validation`,
`waiver-*`) cannot be waived either. The evidence rules
(`missing-*-evidence`, `partial-*-evidence`) are deliberately
waivable through an audited waiver only (see Waivers). `explain <rule>` prints the same
catalog entry plus remediation.

## Policy

Resolution order: defaults ← embedded `policy` ← `--policy` file.
Scalar fields replace; per-tier dicts merge per tier; `waivers`
replaces wholesale when present in the file. Pin `"waivers": []` in
the policy file or embedded waivers merge in. The report names
`policy_source` (`defaults`, `embedded`, `policy-file`, or
`policy-file+embedded`) and prints the effective policy (minus
waivers). Unknown policy fields/tiers and mistyped values are
`policy-validation` failures; in masked mode unknown names are never
echoed. Values outside hard bounds are clamped to the bound and fail
with `policy-hard-floor` — weakening is both neutralized and reported.

> **Defaults vs hard floors.** The defaults in the tables below are
> deliberately stricter than the hard bounds (critical rotation
> default 30d vs hard maximum 90d; evidence-rate default 0.9 vs hard
> floor 0.5; export-age default 72h vs hard maximum 168h). A policy —
> embedded or file — may relax a default down to its hard bound
> *without* a `policy-hard-floor` finding; only crossing the bound
> clamps and FAILs. The floors are a backstop against a gate that
> proves nothing, not a recommended operating point: thresholds worth
> enforcing belong in a pinned `--policy` file the exporter cannot
> edit.

Per-tier policy (default; hard bounds in brackets — outside = clamp + `policy-hard-floor` FAIL):

| Field | low | medium | high | critical |
|---|---|---|---|---|
| `max_rotation_days` | 365 [1–730] | 180 [1–365] | 90 [1–180] | 30 [1–90] |
| `expiry_warn_days` | 7 [1–365] | 14 [3–365] | 30 [7–365] | 30 [14–365] |
| `unused_revoke_days` | 180 [1–730] | 90 [1–365] | 60 [1–180] | 30 [1–90] |
| `max_consumers` | 25 [1–100] | 10 [1–25] | 5 [1–10] | 3 [1–5] |
| `max_overlap_days` | 30 [0–90] | 14 [0–30] | 7 [0–14] | 3 [0–7] |
| `max_human_session_hours` | 24 [1–72] | 12 [1–48] | 8 [1–24] | 4 [1–8] |

Scalar policy:

| Field | Default | Hard bounds |
|---|---|---|
| `due_soon_warn_days` | 14 | [3, 90] |
| `never_used_grace_days` | 30 | [0, 90] |
| `max_active_versions` | 2 | [1, 2] |
| `break_glass_test_interval_days` | 90 | [7, 180] |
| `max_export_age_hours` | 72 | [1, 168] |
| `future_tolerance_minutes` | 5 | [0, 60] |
| `min_usage_evidence_rate` | 0.9 | [0.5, 1.0] |
| `min_consumer_evidence_rate` | 0.9 | [0.5, 1.0] |
| `min_fingerprint_evidence_rate` | 0.9 | [0.5, 1.0] |
| `waiver_max_days` | 90 | [1, 90] |
| `small_inventory_warn_below` | 2 | [2, 50] |

## Waivers

**Evidence-rule waivability is a deliberate design decision.**
`missing-*-evidence` and `partial-*-evidence` (including
zero-coverage errors) are waivable — unlike integrity and machinery
rules — because an estate may legitimately accept a known evidence
gap for a bounded period. The acceptance is never silent: it requires
the full audited-waiver machinery below (named independent approver,
substantive reason, bounded unexpired window), yields
`PASS_WITH_WAIVERS` at best, and the skipped checks remain in the
report with their n/N denominators.

Waivers live in policy `waivers[]`: `rule`, `secret_id` (string, or
null for a global waiver), `approver`, `reason`, `approved_at`,
`expires_at` (datetimes with offset). A waiver is rejected
(`waiver-invalid`, FAIL) when: the rule is unknown, integrity, or
non-waivable machinery (`schema-validation`, `empty-export`,
`stale-export`, `future-export`, `policy-hard-floor`,
`policy-validation`, `waiver-*` — a global waiver cannot waive away
staleness, emptiness, schema failures or a clamped weakening attempt,
because that would manufacture evidence the export does not
contain); the
secret does not exist; the approver is not a named individual; the
reason is not substantive (≥40 chars, ≥6 words, ≥5 distinct words, not
filler like "ok"/"accepted risk"); the window is inverted, future-
dated, or longer than `waiver_max_days`; or it duplicates another
waiver for the same rule+secret. Approver = owner is
`waiver-self-approval` (for global waivers, approver matching *any*
owner), checked with Unicode-aware folding: accents stripped, case
folded, Cyrillic/Greek homoglyphs mapped, `Surname, First` reordered,
initials matched (`D. Levi` = `Dana Levi`), common nicknames folded
(`Bob` = `Robert`); `Ann` ≠ `Anna`. Expired waivers are
`waiver-expired` (FAIL) and waive nothing. A waiver matching no
finding warns (`waiver-unused`). A waiver whose matched findings are
all integrity is rejected. Applied waivers mark findings `waived`,
are listed in the report, and yield `PASS_WITH_WAIVERS` at best.

## Masked report

`--masked` pseudonymizes secret ids, owners, service ids,
fingerprint refs, waiver approvers, `source_system`, and unknown
field names wherever they appear in report *values*, including dotted
ids and unicode/JSON-escaped forms, using a per-report random salt
(pseudonyms cannot be confirmed against candidate values, and differ
between runs). Structural keys and vocabulary (rule names, tiers,
environments, verdicts) are never corrupted: a secret literally id'd
`prod` is pseudonymized in subject/message positions while
`by_environment.prod` stays intact. The fingerprint is replaced with a
salted `masked-…` token. Counts, dates, severities and rule names
remain — that is the point of a shareable report.

## Fingerprint

`sha256:` over a canonical form of the export (embedded policy
replaced by effective + attempted policy) with sorted keys,
order-insensitive lists (secrets, services, consumers, scopes,
waivers may be reordered freely), and int/float/bool distinguished.
Any content change — including a clamped policy-weakening attempt —
changes the fingerprint. It is a one-way hash; it never contains a
secret value (and an export containing one fails on its own finding
regardless).

## Report shape

JSON reports contain: `tool`, `version`, `verdict`, `generated_at`,
`evaluated_at`, `source_system`, `policy_source`, `fingerprint`,
`masked`, `summary` (totals by status/tier/environment, overdue/
expired/due-soon/expiring/never-rotated/unused/break-glass counts,
evidence n/N pairs and rates, finding counts, overdue/expired rates
as `n/N` strings), `findings` (priority-ordered: unwaived, integrity,
errors, tier, days overdue; each with rule/severity/integrity/subject/
tier/title/message/details/waived), `remediation` (unwaived findings
in the same order with concrete actions — overdue critical first),
`waivers_applied`, `waivers_rejected`, `skipped_checks` (check,
eligible, evaluated, skipped, reason), and `effective_policy`.
`--format text|md` renders the same content for humans.

## Honest limits

The gate judges the export, not the vault: secrets missing from the
export are invisible; `fingerprint_ref` reuse detection depends on the
exporter fingerprinting values one-way and consistently; usage and
consumer evidence is exporter-reported (coverage-gated, not
independently verified). Credential-pattern scanning catches common
shapes, not every secret format — the real control is an exporter that
cannot emit values. A uniformly wrong exporter clock is not
detectable offline; mutually inconsistent timestamps are flagged.
Owner/approver personhood is heuristic (name shape), not identity
proof.
