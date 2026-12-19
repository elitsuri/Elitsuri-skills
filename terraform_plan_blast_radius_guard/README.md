# Terraform Plan Blast-Radius Guard

Gate `terraform apply` on the plan itself. Feed it `terraform show -json`
output — raw, or wrapped with plan metadata, policy and waivers — and it
fails closed on protected-resource destroys/replaces, production
deletions, newly introduced public exposure, IAM wildcard policies,
encryption/deletion-protection/backup regressions, stale or errored
plans, and unknown-after-apply critical attributes. Audited expiring
waivers, a 0-100 blast-radius score, and a policy fingerprint for CI.
Offline, read-only, standard library only, attribute values never printed.

## Quick start

```bash
terraform plan -out=plan.tfplan
terraform show -json plan.tfplan > plan.json
python3 scripts/terraform_plan_guard.py check plan.json
echo "exit=$?"   # 0 PASS, 2 warnings, 3 FAIL, 1 bad input
```

Try the bundled examples:

```bash
python3 scripts/terraform_plan_guard.py check --now 2026-01-01T10:00:00+00:00 examples/plan-safe.json
python3 scripts/terraform_plan_guard.py check --now 2026-01-01T10:00:00+00:00 examples/plan-dangerous.json
```

## Commands

`check`, `report` (Markdown), `explain <address>`, `simulate --exclude
<glob>`, `fingerprint`, `template`. See `SKILL.md` for the full policy
model and `docs/protocol.md` for CI placement and waiver auditing.

## Tests

```bash
python3 -m pytest tests -q   # 92 tests
```

MIT licensed. No API keys, no network, no state access.
