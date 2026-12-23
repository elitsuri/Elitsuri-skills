# JewelDesk Pro — independent adversarial review

Reviewer: independent adversarial reviewer (not the builder).
Scope: `README.md` and `docs/REPORT.md` claims verified against the
public service API / CLI only. No product code, tests, docs (other
than this file) or queue files were edited. Probes were throwaway
scripts under `/tmp` (`jewel_probes.py`, `jewel_restore_probes.py`,
`jewel_probes3.py`) driving `JewelService`, `jeweldesk.io_csv`
backup/restore/CSV, and the real HTTP dashboard on 127.0.0.1.

## Score

**7.5 / 10 — ship gate FAIL** (gate is ≥9/10 with no critical/major
open).

- Critical: **0**
- Major: **5**
- Minor: **7**

The core is strong: the full test suite passes, money/gift/invoice/
retail/claim-aggregate/unclaimed/concurrency invariants held under
probing, and restore validation rejected almost every inconsistent
tamper tried. The gate fails on five reproduced major findings,
three of them direct bypasses of stated deposit/claim-cap gates.

## Verification performed (real numbers)

- Test suite: `PYTHONPATH=src python3 -m unittest discover -s tests`
  from the product directory — **464 tests ran, OK** (5.504 s),
  matching the README/REPORT claim of 464.
- CLI: `PYTHONPATH=src python3 -m jeweldesk --help` — **151
  commands** counted, matching the claim.
- Adversarial probes: **282 checks** in three throwaway scripts
  (180 service/pipeline/money/payroll/inventory/CSV/web + 65
  restore-tampering + 37 follow-up/self-consistency). Failures
  clustered into the 12 findings below; everything else passed,
  including:
  - Metal/stone/ring math: README worked example exact (4,200 mg
    18k → 3,150 mg pure, 18,900 cents at 6,000 cents/g, alloy
    4,500 cents/g; 0.50 ct at 400,000 cents/ct = 200,000 cents);
    9k/14k/22k/24k permille 375/585/916/999; silver 925 and
    platinum 950 values; half-up rounding edges; US 7 = UK N =
    EU 54 = 544 (0.1 mm), UK F/Z and EU/circumference round-trips;
    purity/metal mismatches, bool/float inputs rejected.
  - Pipeline: stage skipping (intake→bench/ready/collected),
    bench without approval or with partial deposit, ready without
    QC, collected with balance, cancel after bench / with money
    held / with live invoice — all rejected. QC boundaries
    (100 mg / finish 80 / stone variance 0 pass; 101 mg, 79, 1,
    sizing unverified fail), latest-check-wins, `qc_min_checks=2`,
    valuation exemption, stale pre-rework QC pass (same day)
    rejected after rework epoch increment, thresholds frozen
    after ready.
  - Deposit growth: post-approval line raised deposit due
    9,000 → 51,500 cents and blocked bench until topped up;
    growth during bench blocked quality_check. Refund below
    deposit due rejected in bench_work and ready (but see M2).
  - Money: overpayment, bool/float cents, refund over remainder,
    idempotency replay with a different amount — rejected;
    same-key replay charged once. Gift double-spend and
    EUR-card-on-USD-job rejected; future `as_of` gift expiry
    rejected with balance intact.
  - Invoices/retail: gross = job total, second live standard
    rejected, line/discount changes after invoicing rejected,
    supplementary cumulative bound and total tracking, credit
    below paid rejected then allowed after refund, void rules,
    voided number not reissued (next was INV-000002). Retail
    discounted-share returns summed to the cent (333/333/334
    with 100 discount → refunds total exactly 900; 3×100 with
    100 discount → per-unit refunds total exactly 200); return
    after invoicing auto-credited (net invoiced = 1,000 kept);
    manual credit/supplementary on retail rejected.
  - Claims/unclaimed: cap = min(declared, total×multiplier)
    (180,000 on an 18,000 job), aggregate cap across two claims
    enforced, pay over approved rejected, declared-currency
    mismatch rejected at job creation. Future `as_of` storage
    accrual / mark-unclaimed rejected with no fee invented;
    storage fee 250 cents for 1 billable day, idempotent per
    day; pre-free-period warnings did not count toward disposal;
    final-warning grace and notice period enforced; disposal
    with write-off then refund rejected.
  - Payroll/inventory: double piece payment for a done stage
    rejected (rework path works), shift overlap rejected,
    adjacent shift allowed, >24 h shift rejected, commission
    net of refunds (500 → 300 after a 4,000 refund) and reversed
    on retail return. Multi-line material consumption
    all-or-nothing, idempotency exactly-once for consume and
    add-material, return-more-than-consumed rejected, and
    8-thread concurrent payments could not over-collect
    (paid exactly 18,000) nor double-consume under one key.
  - Registry/CSV/demo/web: customer contact uniqueness among
    active (case/format-insensitive, reuse after deactivate,
    colliding reactivate rejected), identifying-marks uniqueness
    normalized, stone removal with open job rejected, purity/
    weight/stone range validation. CSV formula injection escaped
    for `=`, `+`, `@`, `-`, leading-space and tab forms; import
    all-or-nothing with rollback; demo-seed into a non-empty DB
    rejected, second seed a no-op, demo counts 4 pieces / 3 jobs
    as claimed. Dashboard binds 127.0.0.1 only (0.0.0.0 refused),
    GET / and /health 200, POST/DELETE 405, foreign and
    `127.0.0.1.evil.com` Host headers 403, unknown path 404.
  - Restore tampering rejected (each into a fresh DB): unknown
    top-level/row fields, foreign app marker, bool/future schema
    version, unknown/wrong-typed settings, missing/extra tables,
    bool-as-int, float and NaN money, dangling references,
    duplicate active email/marks, deleted gift redeem ledger
    (double-spend), gift adjust without reason, claim cap
    inflated on job+claim, claim approved over cap, declared
    currency mismatch, invoice gross inflated vs job total,
    duplicate invoice number, QC epoch bumped on a ready job,
    QC log epoch tampered, QC readings tampered to fail, frozen
    QC checks = 0, ready job with no QC logs, piece purity
    gold/925, negative/huge weight, huge carat, stone count 0,
    ring size on a necklace, bench job without approval,
    collected-but-unpaid job, deposit due zeroed, inventory
    quantity vs stock ledger, deleted stock move, extra payment
    over job total, retail total/share inflation, garbage
    `exported_at`. Lowered sequence counters with identifiers
    present did not reissue numbers; a voided INV-000001 was
    not reissued after restore; idempotency keys survived
    restore (no double charge, different amount conflicted).
  - Not counted as findings (documented unsigned-backup caveat):
    consistently rewritten backups that are indistinguishable
    from genuine operations were accepted — e.g. a fake gift
    `adjust` ledger entry with a reason (+5,000), gift
    payment+ledger consistently inflated within the job total,
    claim basis/multiplier/declared value consistently raised
    everywhere, frozen QC thresholds loosened together with the
    readings, and retired-identifier + counter + void-row
    removal reissuing INV-000001 into a fresh DB. README/REPORT
    explicitly state validation catches inconsistency, not
    authorship, so these are within the stated limitation.

## Major findings

### M1. Deposit gate bypass via a tiny approved estimate — and the resulting state fails its own backup restore

README: work cannot start until the estimate is approved and the
deposit (configurable percent) is collected; post-approval growth
raises the deposit due. But the initial approval does not floor
the deposit basis at the job total.

Repro (PRONG job, total 18,000 cents, deposit_percent 50):

1. `advance_job(job, "assessment")`
2. `approve_estimate(job, approved_cents=2)` →
   `approved_estimate_cents=2`, `deposit_due_cents=1` (not 9,000).
   Same result via `update_job(job, estimate_cents=2)` before a
   default approval.
3. `collect_deposit(job)` collects 1 cent;
   `advance_job(job, "bench_work")` succeeds with 1 cent held on
   an 18,000-cent job.
4. `backup()` then `restore()` into a fresh DB is **rejected**:
   `invalid backup: deposit due does not reconcile` — the live
   API produces a state its own backup validation refuses.

### M2. Deposit refund floor bypassed while on hold from bench work

README: "a refund after bench work starts cannot drop held money
below the deposit due." The guard lists bench_work/quality_check/
ready/unclaimed but not on_hold.

Repro: advance a PRONG job to bench_work (deposit 9,000 held,
due 9,000), `hold_job(job)` (hold_from=bench_work), then
`refund_payment(deposit_payment_id, 100)` succeeds → held
8,900 < due 9,000. `resume_job` returns it to bench_work in that
state (only the later quality_check advance re-checks).

### M3. Zero claim-cap multiplier produces the maximum cap, not zero

README: claims enforce "one aggregate liability cap … including
the zero-cap case, which stays zero."

Repro: `update_settings(claim_cap_multiplier=0)`, then create a
job on a piece with declared value 1,200,000 cents →
`claim_cap_cents=1200000` (the full declared value), and
`approve_claim(claim, 1)` succeeds. Setting the multiplier to
zero — the only way to ask for a zero cap — instead removes the
total-based bound entirely.

### M4. Restore does not replace settings wholesale; incomplete settings are accepted and inherit the target's policy

README: restore validation includes "settings replaced wholesale".

Repro: in the target DB set `deposit_percent=99` and
`free_storage_days=999`. Take a genuine backup, replace its
settings with `{"shop_name": "X"}` (or `{}`), and restore. The
restore is accepted and the target's `deposit_percent="99"` /
`free_storage_days="999"` survive — missing keys are neither
rejected nor reset to defaults, so a tampered/incomplete backup
silently inherits whatever policy the target happened to have.

### M5. Bench assignment piece pay is earned at intake and after cancellation

README/REPORT: piece rate is paid once per stage per job, on
bench assignments. Nothing ties finishing an assignment to the
job having been approved, deposited, or even still live.

Repro (master jeweller, piece_rate_bps 2000, PRONG job total
18,000): at **intake** (no estimate approval, no deposit)
`assign_job(job, staff, stage="soldering")`, `start_assignment`,
`finish_assignment` → `piece_cents=3600`, and payroll shows
3,600 piece cents. Separately: start an assignment, `cancel_job`,
then `finish_assignment` still succeeds with `piece_cents=3600`
in payroll for the cancelled job.

## Minor findings

### m1. QC verdict is not frozen per check (REPORT claim false)

REPORT: "verdict frozen per check." In fact `qc_status`
recomputes pass/fail from current settings and ignores the
row's frozen `passed` flag. Repro: in quality_check log
`log_qc(job, 500, 10, 0, sizing_ok=True)` → row `passed=0`,
gate fails. Then loosen settings
(`qc_weight_tolerance_mg=100000`, `qc_min_finish_score=0`) with
no new check → `qc_status.passed=True` and `advance_job(job,
"ready")` succeeds on the failed check. Conversely tightening
`qc_min_finish_score` to 100 after a passing check (finish 95,
row `passed=1`) retroactively fails the gate. (Thresholds
changed *after* ready are correctly frozen — verified.)

### m2. Materials can be consumed and billed in assessment, before approval/deposit

README: "Work cannot start until the customer has approved the
estimate and the deposit is collected." Repro: PRONG job in
assessment, estimate not approved, 0 paid →
`add_material_to_job(job, clasp_item, 1)` succeeds (line billed
4,200 cents, stock 12→11) and `consume_materials(...)` likewise
succeeds in assessment.

### m3. Piece weight/metal/purity and stone additions are not frozen while a job is open

Stone *removal* with an open job is blocked to protect the
frozen intake count, but the symmetric changes are allowed.
Repro with an open job (intake 4,200 mg / 1 stone):
`add_stone(piece, "ruby", carat_hundredths=10)` succeeds;
`update_piece(piece, weight_mg=9999)` succeeds;
`update_piece(piece, metal_type="silver", purity="925")`
succeeds. The job's frozen intake values are unaffected, but
the piece record diverges from what QC is compared against.

### m4. Gift-card sale commission is not reversed when the card is cancelled

Repro: staff with commission_bps 500 issues a 10,000-cent gift
card → payroll commission 500. `cancel_gift_card(card)` pays the
balance back out, but payroll commission remains 500 (unlike job
and retail refunds, which correctly net commission).

### m5. Future shifts are included in payroll

Repro: on 2026-03-02, `add_shift(staff, "2027-01-01T09:00+00:00",
"2027-01-01T17:00+00:00")` is accepted and `payroll(staff)`
(with no date range) already includes 36,000 cents hourly /
480 minutes for work almost a year in the future.

### m6. Stock-return idempotent replay errors instead of returning the original result

Repro: consume 3 clasps on a bench job, then
`return_stock_to_shelf(item, 2, job, idempotency_key="ret1")`
succeeds (stock 11). Replaying the identical call raises
`ValidationError: cannot return more material than the job
consumed` instead of returning the original move. No double
return occurs; the retry contract is broken.

### m7. Restore accepts an impossible intake stone count

Repro: take the genuine backup of a ready job whose piece has
1 active stone, set `jobs[0].intake_stone_count=99`, restore
into a fresh DB → accepted. Stone removal is blocked while a
job is open, so the active count can never have dropped from
99 to 1 during this job; the tampered intake snapshot (the QC
comparison basis) is not cross-checked.

## Claim check summary

- True as claimed: 464 tests, 151 CLI commands, worked metal/
  stone example, ring-size example, demo counts, localhost-only
  read-only dashboard, and the invariants listed under
  Verification.
- False / not as claimed: deposit gate (M1, M2), zero-cap claim
  (M3), settings replaced wholesale on restore (M4), QC verdict
  frozen per check (m1).

## Verdict

**7.5/10, gate FAIL** — 0 critical, 5 major (M1–M5), 7 minor
(m1–m7). Fixing the deposit-basis floor (M1), the on-hold refund
guard (M2), zero-multiplier cap semantics (M3), wholesale
settings restore (M4) and assignment-finish job-state gating
(M5) would bring this to the ≥9 ship range; the remaining
minors are consistency/documentation-level.
