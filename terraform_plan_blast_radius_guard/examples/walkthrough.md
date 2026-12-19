# Walkthrough

Both examples are wrapped plans authored by `platform-team` for the
`prod` workspace at `2026-01-01T09:00:00+00:00`; run them with
`--now 2026-01-01T10:00:00+00:00` so the plan is one hour old.

## plan-safe.json — PASS, blast radius 0

An S3 bucket tag/ACL update that changes nothing dangerous, plus a new
Lambda with the required `owner`/`environment` tags. No destroys, no
exposure, no unknowns. Exit 0, `apply_allowed=true`.

## plan-dangerous.json — FAIL, blast radius 100

Three breaking findings, each a classic incident shape:

1. `destroy-protected` — `aws_db_instance.main` is deleted. In a
   production workspace this would fail even unprotected; as a database
   it fails anywhere without a waiver.
2. `public-sensitive-port` — the web security group moves from HTTPS on
   a private CIDR to SSH (`22`) open to `0.0.0.0/0`. Introduced exposure
   is breaking and non-waivable; the accompanying `open-cidr` warning
   shows the lesser signal too.
3. `iam-admin-wildcard` — a new IAM policy grants `Action: "*"` on
   `Resource: "*"`. Non-waivable by default.

Score: 40 + 30 + 30 = 100 (capped). Exit 3, `apply_allowed=false`.

Try the what-if split: `simulate examples/plan-dangerous.json --exclude
'aws_db_instance.*' --now ...` still fails on exposure and IAM — the
database was never the only problem. That is the gate working as
intended: each dangerous shape must be fixed or waived on its own
merits, and two of these three cannot be waived at all.
