---
name: terraform-plan-blast-radius-guard
description: Gate `terraform apply` on the plan itself — detect destroys and replaces of protected resources, production-workspace deletions, newly introduced public exposure (sensitive ports, public ACLs, publicly accessible databases), IAM wildcard policies, encryption or deletion-protection removal, backup-retention cuts, stale or errored plans, and unknown-after-apply critical attributes, with audited expiring waivers, a 0-100 blast-radius score, and a policy fingerprint for CI. Offline, read-only, no API keys, no network, attribute values never printed.
version: 1.0.0
---

# Terraform Plan Blast-Radius Guard

Use this skill in the gap between `terraform plan` and `terraform apply`,
where most infrastructure incidents are still cheap to stop. A plan is a
long diff nobody fully reads under time pressure; this skill reads all of
it, every time, against the policy the team agreed on, and answers one
question: may this plan be applied. It consumes `terraform show -json`
output — raw, or wrapped with plan metadata, policy and waivers. It never
runs Terraform, never touches state or cloud APIs, never writes a file,
and never prints attribute values, so its output is safe to paste into a
pull request even when the plan file itself is a secret.

## The hard gate: what is never done

- **No apply on anything but a checked plan.** `check` exit `0` is PASS,
  `2` is PASS_WITH_WARNINGS, `3` is FAIL (breaking findings), `1` means
  the gate itself failed — malformed JSON, unknown keys, duplicate
  addresses, invalid actions, email-shaped author/approver — fail closed.
  CLI usage errors also exit `1`, never `2`, so a typo'd flag in CI
  cannot masquerade as PASS_WITH_WARNINGS.
- **Destroying protected types is breaking.** Databases, buckets, KMS
  keys, clusters and namespaces (16 shipped types across AWS/GCP/Azure/
  Kubernetes, extendable in policy) may not be destroyed or replaced
  without a waiver. In a production workspace (`prod`/`production` by
  default) *any* destroy or replace is breaking. Elsewhere destroys warn
  up to `max_unprotected_destroys` (default 3) and replaces up to
  `max_replaces` (default 5); past the budget the plan fails as a whole,
  because mass deletion is a different event from one deletion.
- **New exposure blocks; old exposure stays visible.** Introducing a
  public sensitive port (22/3389/3306/5432/6379/27017 and friends open to
  `0.0.0.0/0` or `::/0`, all-protocol or all-port rules included), a
  public ACL, a publicly accessible database, or an IAM `Action: "*"`
  policy is breaking. The same exposure already present in `before` and
  unchanged downgrades to a warning: pre-existing debt is reported, not
  allowed to block unrelated work forever. Public HTTP/HTTPS ingress,
  public IPs, unblocked public ACLs, service-level IAM wildcards
  (`s3:*` on `*`) and write actions on `*` warn.
- **Data-protection regressions block.** Encryption switched off on a
  protected type, a removed `kms_key_id`, `deletion_protection` going
  true-to-false, backup retention cut to zero, or `skip_final_snapshot`
  becoming true on a protected type are breaking; lesser versions warn.
  These are the changes that turn a later accident into data loss.
- **Stale and errored plans never apply.** A plan older than
  `max_plan_age_hours` (default 24) with `apply_planned` is breaking —
  state moves, and applying yesterday's diff is a classic incident. An
  `errored` plan and a future-dated plan are breaking. A raw export with
  no timestamp warns that freshness is unverifiable instead of
  pretending.
- **Unknown is not safe.** If a protected resource has
  unknown-after-apply critical attributes (encryption, deletion
  protection, public accessibility, ACL, backup retention, KMS key), the
  gate cannot verify them and fails closed. More than
  `max_unknown_values` (default 50) unknowns overall warns that the
  reviewed plan is not the applied plan.
- **Waivers are audited and expire.** A waiver names an address (glob
  allowed) and finding codes, an approver who is not the plan author, an
  auditable reason, and an expiry within `max_waiver_days` (default 7).
  It downgrades matched breaking findings to warnings and stamps who
  waived them until when. Invalid waivers are themselves breaking;
  unused waivers warn so they cannot silently cover a future plan.
  `iam-admin-wildcard` and `public-sensitive-port` are non-waivable by
  default, and audit failures (`invalid-waiver`) can never be waived:
  some doors do not get an approval form. Waiver codes must be named
  explicitly (no `*`), the address must scope to resources (globs
  allowed), and plan-level findings (budgets, stale plan) are waived
  with address `plan`.
- **Weakening policy is visible.** Raising any budget/age limit or
  dropping shipped protected types, required tags, production
  workspaces or non-waivable codes versus the defaults surfaces as a
  `policy-weakened` finding — breaking when an apply is planned, so a
  plan cannot weaken its own gate and still ship. The policy fingerprint lets CI pin the
  exact policy and detect silent weakening between runs.
- **Values are never printed.** Findings carry addresses, types and
  codes only. Sensitive attributes, outputs and variables are counted,
  never echoed; `explain` lists changed attribute *names* only. Treat
  the plan file itself as a secret — the tool says so when it contains
  sensitive values.

Every result carries a **blast-radius score (0-100)**: weighted by
finding severity and kind (protected destroy 40, public sensitive port
or IAM admin 30, stale plan 20, waived findings at quarter weight), so a
reviewer can triage "small plan, huge blast" at a glance and teams can
track the score trend per workspace.

## The flow

```text
terraform plan -out=plan.tfplan
  -> terraform show -json plan.tfplan > plan.json
  -> check     in CI on the PR and again immediately before apply
  -> explain   one resource: actions, changed attribute names, findings
  -> simulate  what-if: drop address globs (split the apply) and re-gate
  -> report    Markdown for the PR / change ticket, values never printed
  -> apply     a human applies only plans the gate allowed
```

## Commands

All commands are read-only and offline. Input is a JSON file path, or
`-` for stdin (50 MB cap, sized for real plans).

```bash
terraform show -json plan.tfplan > plan.json
python3 scripts/terraform_plan_guard.py check plan.json            # raw export
python3 scripts/terraform_plan_guard.py check wrapped.json         # + meta/policy/waivers
python3 scripts/terraform_plan_guard.py check --json plan.json     # machine-readable
python3 scripts/terraform_plan_guard.py report plan.json           # Markdown, exit mirrors check
python3 scripts/terraform_plan_guard.py explain plan.json aws_db_instance.main
python3 scripts/terraform_plan_guard.py simulate plan.json --exclude 'aws_db_instance.*'
python3 scripts/terraform_plan_guard.py fingerprint wrapped.json   # pin policy in CI
python3 scripts/terraform_plan_guard.py template                   # starter wrapper JSON
```

`check`/`report`/`explain`/`simulate` accept `--now ISO` to replay a
snapshot against a fixed clock. `explain` and `fingerprint` are
informational and exit `0` when the input is valid, whatever the
verdict — gate applies on `check`, not on them. `simulate` never
mutates the input; it re-gates the plan minus the excluded globs so a
team can see whether splitting the apply clears the gate.

## Input shape

Raw `terraform show -json` works as-is. The wrapper adds three optional
keys around the same `resource_changes`:

```json
{
  "plan": {"author": "platform-team",
           "created_at": "2026-01-01T09:00:00+00:00",
           "workspace": "prod", "apply_planned": true},
  "policy": {"max_unprotected_destroys": 3,
             "protected_types": ["aws_db_instance", "..."]},
  "waivers": [{"address": "aws_db_instance.legacy",
               "codes": ["destroy-protected"],
               "approver": "security-team",
               "reason": "approved decommission, ticket INFRA-123",
               "expires_at": "2026-01-03T09:00:00+00:00"}],
  "resource_changes": [ "...terraform native entries..." ]
}
```

Author and approver are team aliases — email-shaped values are rejected
so reports stay free of personal data. Timestamps must carry a timezone.
Policy defaults: 3 unprotected destroys, 5 replaces, 24h plan age, 7-day
waivers, 50 unknown values, required tags `owner`+`environment` (tag map or GCP labels;
untagged cloud resources warn), production workspaces
`prod`/`production`, 16 protected types, non-waivable IAM-admin and
public-sensitive-port findings. Data resources are counted and ignored;
moved resources are informational, deposed instances warn.

## What this skill does not do

It does not run Terraform, read state, call cloud APIs, estimate cost,
verify that the plan matches the configuration, or judge whether a
change is *desired* — only whether it is dangerous in the specific ways
above. It cannot see exposure created outside the plan, values that are
unknown until apply beyond flagging them, or policy documents built by
data sources it cannot parse (unparseable policy JSON containing a
wildcard action still fails closed). Choosing protected types, budgets
and production workspaces remains a human decision; this skill makes
that decision enforceable and its weakening visible.

## Files

- `scripts/terraform_plan_guard.py` — the whole tool, standard library only.
- `tests/test_terraform_plan_guard.py` — 92 tests: destroys/replaces and
  budgets, exposure introduced vs pre-existing, IAM wildcards, data
  protection, freshness, unknowns/sensitive masking, waivers,
  policy weakening, fingerprint, blast score, validation, CLI exit codes.
- `examples/plan-safe.json` — PASS in a production workspace.
- `examples/plan-dangerous.json` — FAIL, blast radius 100: protected
  database destroy, SSH open to the world, IAM admin wildcard.
- `examples/walkthrough.md` — the worked findings for both examples.
- `templates/wrapped-plan-template.json`, `templates/ci-workflow.yml`.
- `docs/protocol.md` — operating protocol: CI placement, waiver audit,
  policy pinning, incident patterns this gate exists to stop.
