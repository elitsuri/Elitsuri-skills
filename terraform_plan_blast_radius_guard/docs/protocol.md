# Operating protocol

## Where the gate runs

1. **On the pull request**, against the plan produced for the target
   workspace. FAIL blocks merge; warnings are reviewed like failing
   lint — fixed or explicitly accepted in the PR thread.
2. **Immediately before apply**, against a freshly generated plan. The
   PR plan is evidence, not the artifact being applied; state may have
   moved. The freshness limit (24h default) exists to force this.
3. **Never** as a substitute for reviewing the plan. The gate catches
   known-dangerous shapes; it does not judge intent.

## Wrapping the export

Raw `terraform show -json` works, but the wrapper unlocks the strict
checks: `plan.author` (team alias), `plan.created_at`, `plan.workspace`
(production detection) and waivers. Generate the wrapper in CI from the
same job that runs `terraform plan`, so author and timestamp cannot be
hand-edited after the fact. Treat `plan.json` as a secret artifact:
short retention, no PR comments with raw content. The guard's own
output is value-free and safe to publish.

## Waivers

- One waiver per planned dangerous action, scoped to the exact address
  and codes. Glob waivers are for genuine families (a fleet of identical
  decommissions), not convenience.
- Approver is never the plan author; the reason cites a ticket.
- Expiry is short (7 days max by default). An expired or unused waiver
  is a finding, not clutter — remove it in the same PR that removes the
  need.
- IAM admin wildcards and public sensitive ports are non-waivable by
  default. If a team truly needs an exception, changing
  `non_waivable_codes` is a policy change: it will surface as
  `policy-weakened` and change the fingerprint, which is the point.

## Policy pinning

Commit the policy with the infrastructure code. In CI, run
`fingerprint` and compare against the committed value; a mismatch means
the policy changed and deserves its own review line, separate from the
infrastructure change it would otherwise hide inside. Review
`policy-weakened` warnings as security changes, not config tweaks.

## Incident patterns this gate exists to stop

- A refactor renames a resource without a `moved` block; the plan
  quietly destroys and recreates the production database.
- A security-group edit opens SSH to `0.0.0.0/0` "temporarily" and the
  plan diff buries it among tag changes.
- A debugging session sets `publicly_accessible = true` or attaches an
  admin policy, and the change rides along with unrelated work.
- Friday's plan is applied Monday against moved state.
- `deletion_protection` is disabled in one PR and the destroy lands in
  the next, each looking harmless alone.
- Backup retention is cut to zero during a cost sweep.

## Tuning

Start with defaults in warning-only mode on non-production workspaces
for a week, read every finding, then enforce. Add your stateful types
to `protected_types` (queues with in-flight messages, search domains,
anything whose recreation loses data). Tighten budgets before loosening
them; every loosening is reported anyway.
