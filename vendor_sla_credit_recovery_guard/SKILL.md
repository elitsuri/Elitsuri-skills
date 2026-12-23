---
name: vendor-sla-credit-recovery-guard
description: Gate vendor SLA service-credit recovery offline over a normalized JSON export of vendor contracts and measurement periods — recompute availability (gross downtime minus excluded minutes over total minutes, exact decimal math) and service credits (strict breach below target, highest applicable tier, cap applied, round-half-up integer cents, currencies never mixed) from raw evidence, never trusting declared availability/credit/summary values (mismatch is an unwaivable integrity failure), catch money leaking out of the claim lifecycle (unclaimed credits approaching or past the claim deadline, ownerless claims, late/under-claimed/stale claims, approved-but-uncredited aging, short credits, denials with and without reasons, claims where no credit is owed), audit exclusions (reason allowlist with case/whitespace normalization, materiality-aware evidence requirements that splitting cannot evade, excluded-share abuse thresholds, exclusion sums reconciled to the minute), reconcile incidents by union duration with overlaps merged (counted union vs effective downtime, excluded union vs excluded minutes, naive sum reported so double-counting is visible), validate the tier table (duplicates, non-monotonic credits, tiers above target, tiers over cap or over 100 percent, breach with no applicable tier), flag chronic-breach thresholds per supplied terms and auto-renewal notice risk while a vendor keeps breaching, vendors with no evaluated measurement periods, periods not yet ended at evaluation time (fail when already in breach against the full window or the claim state implies completion), and periods extending beyond a non-renewing contract end, report money at risk per currency (owed, unclaimed, lost, approved-uncredited, under-claimed, fee exposure, vendor concentration) with honest n/N denominators (breach rate, incident-evidence coverage, claim recovery credited/owed) and skipped-check accounting, strict schema (unknown fields anywhere, present-but-null only where nullable, booleans are not numbers, duplicate ids, dangling references, hostile magnitudes, duplicate JSON keys, NaN/Infinity, lone surrogates, stale/future/empty exports never clean-PASS, extreme dates at year 0001/9999 with cap-length claim-deadline/renewal-notice periods evaluated overflow-safely with no traceback), hard policy floors/caps the export cannot weaken, audited expiring waivers (Unicode-aware, token-order-insensitive self-approval folding incl. initials, filler reasons rejected, integrity findings unwaivable, waived never clean PASS), a structurally masked shareable report (vendor/period/incident ids, names, owners, evidence refs, waiver people and unknown fields pseudonymized incl. dotted and escaped forms; salted fingerprint), a canonical order-insensitive fingerprint binding effective and attempted policy, and a remediation plan ordered by deadline urgency then cents at risk. Offline, read-only, no API keys, no network, never contacts vendors, not legal advice.
version: 1.1.1
---

# Vendor SLA Credit Recovery Guard

Use this skill when reviewing vendor contracts and SLA measurement
periods: given a normalized JSON export (schema in `docs/protocol.md`),
it recomputes availability and service credits from raw evidence and
decides PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL. It never
contacts a vendor, never touches the network, and never writes a file.
It is not legal advice: contract terms are user-supplied data.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** Exit `0` is a clean PASS
  only; `1` is FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS; `2` is an
  input/usage error: invalid JSON, duplicate keys, NaN/Infinity
  (including `1e999`), nesting over 100 levels, lone surrogates, invalid
  UTF-8, input over 5 MB, plausibility-cap violations (entity counts,
  cents >10^15, minutes beyond ten years, hostile integer magnitudes),
  a malformed `--policy` file, missing/naive `generated_at`, naive
  `--now` — always a clean error, never a traceback.
- **Unknown or missing data fails closed.** An unknown field anywhere, a
  wrong type (booleans are not numbers), or a present-but-null value
  where the schema does not name it nullable is a FAIL finding
  (`schema-validation`). Duplicate vendor/period/incident ids keep the
  first copy and fail; dangling `vendor_id` fails. Empty vendors or
  periods FAIL (`empty-export`); a vendor with no evaluated periods
  FAILs (`vendor-without-periods`, waivable for a newly signed vendor).
  Stale or future exports FAIL, never clean-PASS. Extreme dates are
  safe: period ends at year 9999 with cap-length `claim_deadline_days`,
  contract ends at year 0001 with cap-length `renewal_notice_days`,
  and huge policy day counts evaluate overflow-safely (deadlines past
  9999 render proleptically, e.g. `10000-01-30`, and are effectively
  never due) — never a traceback on schema-valid input.
- **Declared values are cross-checked, never trusted.** Availability,
  credit cents, and the declared summary are recomputed from raw
  minutes, tiers, and fees; disagreement is an unwaivable integrity
  failure. Availability exactly at target is not a breach; a tier
  triggers only strictly below its `below_percent`; credit is capped,
  then rounded half-up in exact integer cents.
- **Exclusions must earn their minutes.** Reasons must be on the
  vendor's allowlist (case/whitespace-normalized), exclusion minutes
  must sum exactly to `excluded_minutes`, material exclusions need an
  `evidence_ref` (splitting cannot evade materiality), and an excluded
  share of gross downtime above policy thresholds is exclusion abuse.
- **Incidents reconcile by union, not by naive sum.** Counted incidents
  union to effective downtime; excluded incidents union to excluded
  minutes; overlaps are merged and the naive sum is reported.
  Downtime with no incidents is missing evidence, counted as skipped.
- **The claim lifecycle is where money is lost.** Unclaimed credits
  warn, then fail, as the claim deadline (period end +
  `claim_deadline_days`) approaches, and become `lost-credit` after it.
  Late, under-claimed, stale, approved-uncredited, short-credited, and
  denied claims each surface with cents at risk and a concrete next
  action. An unclaimed credit with no owner fails.
- **Unfinished periods never clean-PASS.** A period whose end is after
  the evaluation instant is `period-not-ended`: WARN when merely
  incomplete, FAIL when already in breach against the full window
  (downtime can only grow) or the claim state implies completion.
- **Chronic breach plus auto-renewal is a deadline, not a statistic.**
  Meeting the supplied chronic threshold is reported as a
  termination-right threshold met per supplied terms; inside the
  renewal-notice window it fails until notice is given or renewal is
  consciously accepted. A period extending beyond a non-renewing
  contract's end warns, and fails when credit was claimed for
  post-contract time.
- **Policy cannot be weakened by the export.** Every threshold has a
  hard floor/cap; attempted weakening is a finding and the effective
  value is clamped. Unknown `--policy` fields are exit 2 and never
  echoed; unknown embedded fields fail.
- **Waivers are audited.** Scoped by rule/vendor/period, expiring,
  independently approved (Unicode-aware, token-order-insensitive
  self-approval folding including initials — `Lee, Sam` is `Sam Lee`;
  nicknames such as Samuel/Sam are a documented limitation and are not
  folded), substantive reason required. Integrity findings are
  unwaivable; waived findings never yield a clean PASS.
- **Honest denominators and skipped checks.** Breach rate, incident
  evidence coverage, and claim recovery ship as n/N; checks that could
  not run are listed with counts and reasons, never silently passed.
  Money is reported per currency and never converted.

## Workflow

1. Export vendor contracts + measurement periods to the schema in
   `docs/protocol.md` (start from `templates/export-template.json`).
2. Run `check` (pin `--now` for reproducibility); fix FAILs, especially
   claim-deadline and lost-credit findings, in remediation-plan order.
3. Use `--masked` for shareable reports and `fingerprint` to bind a
   reviewed export + policy in CI (`templates/ci-workflow.yml`).
4. `explain <rule-id>` documents any finding.

See `examples/walkthrough.md` for a worked healthy/breaking pair.
