# Demo protocol

## Gate 0 — earned?
Warm lead + stated/verified pain + one workflow. Otherwise send a generic
labeled example, not a bespoke build.

## Gate 1 — spec
Write the JSON spec (see `examples/demo.example.json`) and run
`python3 scripts/demo_planner.py validate <spec>`. Blockers are stops:
real data, missing label, real credentials, cold lead, >7 steps,
walkthrough >3 minutes, timebox >4 hours, promised-result language.

## Gate 2 — build
Cheapest tool that shows the real flow. Fake names/numbers/business only.
Label "דמו להמחשה — נתונים פיקטיביים" on every screen and recording.
Recorded fallback always. Privacy scan before sending.

## Gate 3 — readiness
`python3 scripts/demo_planner.py score <spec>` must report ready
(score ≥ 80 and zero blockers). Fix missing items; never send a half-demo.

## Send
One pain sentence, link, label, expiry date, one question
(`templates/send-demo.he.md`). Log alias/pain/sent/expiry/outcome.

## Expiry & cleanup
Default 14 days. On expiry: disable links, delete fake workspaces, revoke
test keys, log cleanup. `demo_planner.py expiry <spec> --sent-on YYYY-MM-DD`
prints the dates and today's status.

## Escalation
"Connect my real system for free" → paid delivery (client-delivery skill).
Tool/ad spend for a demo → owner approval with exact cost first.
