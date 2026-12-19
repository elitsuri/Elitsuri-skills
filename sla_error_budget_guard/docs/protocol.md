# Operating Protocol

How to run the error-budget guard so the freeze decision is boring,
auditable, and made before the release — not argued during an incident.

## Cadence

- **Before every release**: run `check` with the release marked
  `planned` and its honest risk level. Exit 3 means the release does
  not ship; exit 2 ships with the warnings attached to the change
  record; exit 1 means the export is broken and nobody ships on a
  broken gate.
- **Daily in cron**: run `check` and post `report` output to the team
  channel. The report carries denominators (services checked, releases
  planned/blocked) so a green line cannot hide a shrinking denominator.
- **Weekly**: review `budget-low`, `pace-ahead-of-window`, and
  `statistically-unclear` warnings. These are the services that will be
  frozen next week if nothing changes.

## Exporting counts

Export total and bad events per service for the current SLO window,
plus the seven burn windows (5m, 30m, 1h, 2h, 6h, 1d, 3d — the pairs
the alert rules use), each with enough traffic to mean anything
(`min_window_events`, default 100). Set `data_updated_at` to when the counts were
actually computed, not when the file was written. Set
`forecast_events_per_day` from recent traffic, not from hope: a forecast
more than 3x the observed daily rate is breaking and blocks releases
(the budget is sized from expected window traffic, so an inflated
forecast inflates the budget); under 0.2x warns.
Use team aliases for `owner`; email addresses are rejected.

## When the gate freezes a release

1. Run `explain <service>` and attach the output to the change record.
   It shows consumed/remaining, burn, Wilson bound, projection, and the
   exact blocking reasons.
2. Options, in order: wait for budget recovery as old bad events age
   out of the window; ship a smaller, lower-risk change if the block is
   the high-risk warning zone; or request a freeze override.
3. An override needs an approver who is not the service owner, a real
   reason (at least 10 characters — write the actual reason), and an
   expiry within the policy limit (default 7 days). It waives the
   freeze/warning zone only. Exhausted budget, a firing page,
   insufficient data, and stale critical data cannot be overridden;
   fix those first.
4. Remove the override from the export after use. An override left in
   place warns as unused, on purpose.

## Exclusions

Exclude bad events only for causes genuinely outside the service (a
third-party outage with its own incident record). Every exclusion needs
a reason and a non-owner approver and is capped (default 20% of bad
events). Raw counts stay in every report. If exclusions become routine,
the SLO definition is wrong — fix the definition in the open, where the
fingerprint change is visible, instead of excluding quietly.

## Pinning the fingerprint

Run `fingerprint` on the production export and pin the hash in CI. The
fingerprint covers policy and each service's SLO target, window, tier,
and owner — not traffic, forecasts, or exclusions. It therefore catches
quiet SLO/policy weakening, but it is not a complete integrity check:
forecast inflation and exclusion abuse are caught by their own findings
in `check`, not by the fingerprint. A fingerprint change in a pull
request deserves the same review as a policy change, because it is one.

## Policy changes

Tightening policy (higher freeze line, lower burn thresholds) is always
safe to merge. Any loosening of any knob versus the shipped defaults
produces `policy-weakened` warnings in every run until the policy is
restored; treat a new warning as a decision that needs a named approver
in the change record, not as noise to ignore.
