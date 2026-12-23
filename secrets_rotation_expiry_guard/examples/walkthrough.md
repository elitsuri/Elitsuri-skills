# Walkthrough

Real captured output (2026-12-20 examples, evaluated at
`2026-12-20T12:00:00Z`). Fingerprints are deterministic for these
inputs; masked pseudonyms differ per run by design.

## Healthy inventory — clean PASS, exit 0

Eight secrets (critical payments key, DB credential, TLS cert, webhook
secret, staging key, CI token, sealed/tested break-glass, one properly
revoked legacy key), declared summary matching recomputation, policy
pinned from the template:

```bash
python3 scripts/secrets_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
```

```text
verdict: PASS
fingerprint: sha256:606427f233edfc34675aea0e104b781395deeceab916dc463686d5881c2ec6fe
policy_source: policy-file+embedded  generated_at: 2026-12-20T10:00:00+00:00  evaluated_at: 2026-12-20T12:00:00+00:00
secrets: 8 total, 7 active, 1 revoked, 0 disabled; overdue 0/7, expired 0/7, never-rotated 0, unused 0, break-glass 1
usage evidence: 6/6 (100%)
consumer evidence: 6/6 (100%)
fingerprint evidence: 6/6 (100%)
findings: 0 (0 errors, 0 warnings, 0 integrity, 0 waived)
```

Note the honest denominators: usage, consumer and fingerprint
evidence are each 6/6, not 7/7 — the break-glass secret is exempt
from all three denominators (it should have neither standing use nor
standing consumers), and the revoked secret is not eligible.

## Breaking inventory — FAIL, exit 1

Seven secrets carrying, among other things: an expired critical prod
key 111 days overdue with a lying declared due date, manual rotation,
env-file storage and 3 active versions; the same value
(`fingerprint_ref`) reused in prod and staging; a critical password in
a repo, never rotated, never used, human access without MFA; an
unsealed, unalarmed, untested break-glass; an expired cert with a
dangling consumer; a revoked secret used after revocation **and
exported with its value** (the value is never printed); a declared
summary claiming zero overdue/expired; an embedded policy trying to
raise the critical rotation cap to 365d (clamped to the 90d hard bound
and failed); and a self-serving waiver with a filler reason and a
one-year window (rejected).

```bash
python3 scripts/secrets_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
```

```text
verdict: FAIL
fingerprint: sha256:ed83a17c95c278ab3ff9d541209fda41677eb9c1f0c3fc24233e26051bb12cd8
policy_source: embedded  generated_at: 2026-12-20T10:00:00+00:00  evaluated_at: 2026-12-20T12:00:00+00:00
secrets: 7 total, 6 active, 1 revoked, 0 disabled; overdue 2/6, expired 2/6, never-rotated 1, unused 1, break-glass 1
usage evidence: 5/5 (100%)
consumer evidence: 5/5 (100%)
fingerprint evidence: 5/5 (100%)
findings: 47 (43 errors, 4 warnings, 11 integrity, 0 waived)

findings (priority order):
- (error, integrity) secret-expired [payments-api-key]: Expired 18.5d ago (expiry 2026-12-01); tier critical, env prod.
- (error, integrity) declared-due-mismatch [payments-api-key]: Declared next rotation 2027-06-01 != recomputed 2026-08-31 (base + 30d interval).
- (error, integrity) exposed-storage [legacy-admin-password]: Stored in repo; treat the value as exposed.
- (error, integrity) secret-expired [tls-old-cert]: Expired 48.5d ago (expiry 2026-11-01); tier high, env prod.
- (error, integrity) reused-secret-value [shared-key-prod]: fingerprint_ref shared with 'shared-key-staging'; the same value is reused across distinct secrets.
- (error, integrity) reused-secret-value [shared-key-staging]: fingerprint_ref shared with 'shared-key-prod'; the same value is reused across distinct secrets.
- (error, integrity) used-after-revocation [revoked-leaked]: last_used_at is after revoked_at.
- (error, integrity) secret-value-in-export [revoked-leaked]: Value-like field at secrets[] — exports must contain metadata only; the value is not shown.
- (error, integrity) declared-summary-mismatch: declared_summary.overdue_count=0 but recomputed value is 2.
- (error, integrity) declared-summary-mismatch: declared_summary.expired_count=0 but recomputed value is 2.
- (error, integrity) declared-summary-mismatch: declared_summary.by_tier.critical=1 but recomputed value is 3.
- (error) rotation-overdue [legacy-admin-password]: Rotation overdue by 202.1d (due 2026-06-01, interval 365d, tier critical).
- (error) rotation-overdue [payments-api-key]: Rotation overdue by 111.1d (due 2026-08-31, interval 30d, tier critical).
- (error) shared-environment [payments-api-key]: Prod secret consumed by non-prod service(s): dev, staging.
- (error) owner-not-named [legacy-admin-password]: Owner 'admin' is not a named individual; critical secrets require an accountable person.
- (error) owner-not-named [payments-api-key]: Owner 'platform team' is not a named individual; critical secrets require an accountable person.
- (error) rotation-interval-too-long [legacy-admin-password]: Rotation interval 365d exceeds policy maximum 90d for critical.
- (error) never-rotated [legacy-admin-password]: Never rotated; age 567d since creation.
- (error) never-used-secret [legacy-admin-password]: Never used; age 567d exceeds grace 30d.
- (error) too-many-consumers [payments-api-key]: 4 consumers exceeds policy maximum 3 for critical.
- (error) privileged-scope [payments-api-key]: 2 consumers hold admin access to a critical secret.
- (error) privileged-scope [payments-api-key]: High-privilege scope(s) payment, admin shared across 4 consumers.
- (error) human-access-unprotected [legacy-admin-password]: Human access without MFA.
- (error) human-access-unprotected [legacy-admin-password]: Human access to a high/critical secret without approval.
- (error) env-file-storage [payments-api-key]: Stored in an env file.
- (error) not-encrypted-at-rest [legacy-admin-password]: Not encrypted at rest.
- (error) no-access-logging [payments-api-key]: Access logging/audit disabled.
- (error) rotation-not-automated [legacy-admin-password]: Rotation mode is 'none'.
- (error) rotation-not-automated [payments-api-key]: Manual rotation for a critical prod secret.
- (error) rotation-unverified [payments-api-key]: Last rotation is not verified.
... (findings continue; remediation plan follows in the same priority
order — integrity and overdue critical first, days overdue stated)
```

47 findings: 43 errors, 4 warnings, 11 integrity. The full remediation
plan is printed after the findings, one concrete action per unwaived
finding.

## Sharing safely

```bash
python3 scripts/secrets_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z --format json --masked
```

Secret ids, owners, service ids, fingerprint refs and the source
system become salted `masked-…` pseudonyms; counts, rules, dates and
severities remain, and structural keys (e.g. `by_environment.prod`)
are untouched.

## Template

`templates/export-template.json` is a minimal two-secret export that
passes clean with the policy template at the documented `--now`; copy
it as the starting point for a real exporter. Remember: metadata
only — if a value ever reaches the export, the gate fails it as
integrity and never prints it.
