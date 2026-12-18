# System Business Demo Builder

Use this skill when a prospect needs to *see* one automation before deciding,
and a small labeled demo would close faster than another explanation. One
verified pain, one workflow, fake data only, fixed timebox, expiry date.

## Decide whether a demo is earned

- Build a demo only from a pain the prospect stated or that was verified from
  a public source. Never invent a pain to justify building.
- One demo shows one workflow end to end (for example: new lead → WhatsApp
  reply → calendar slot → ledger row). A second workflow is a second demo or
  paid work, never scope creep inside the same timebox.
- If the prospect has not replied at all, do not build a bespoke demo. Send a
  generic labeled example instead; bespoke demos are for warm leads only.
- Cap the build at the agreed timebox (default two hours). If the workflow
  cannot be shown inside it, shrink the workflow, not the honesty.

## Non-negotiable demo rules

- **Fake data only.** Invented names, invented numbers, invented business.
  Never load a prospect's or client's real data, exports or screenshots into
  a demo, and never ask for their passwords, tokens or account access to
  build one.
- **Labeled everywhere.** Every screen, recording and message says
  "דמו להמחשה — נתונים פיקטיביים" (illustrative demo, fictional data). The
  label is part of the build, not a caption added later.
- **No promised results.** Show what the workflow *does*, never what it will
  earn or save. No guaranteed savings, no invented conversion rates, no
  "clients like you got X" unless that client consented in writing.
- **Anonymous brand.** No owner's real name, employer or personal accounts in
  the demo, its URL, its filenames or its metadata. Run the privacy shield
  check before anything is sent.
- **Expiry and cleanup.** Every demo gets an expiry date (default 14 days)
  and a named cleanup step: disable links, delete fake workspaces, revoke
  test keys. An expired demo is never quietly left live.

## Build sequence

1. Write the demo spec first (`examples/demo.example.json` shape): pain and
   its source, the single workflow in 3–7 steps, the fake-data set, the
   three-minute walkthrough beats, the one call to action, expiry.
2. Run `scripts/demo_planner.py validate` and fix every blocker before
   building. A blocker is a stop, not a warning.
3. Build with the cheapest tool that shows the real flow (Make/n8n scenario,
   sheet, form, recorded walkthrough). Prefer a live click-through the
   prospect can try; always keep a recorded fallback in case a link dies.
4. Score readiness with `scripts/demo_planner.py score`. Below the ready
   threshold, fix the missing item instead of sending a half-demo.
5. Send with the template in `templates/`: one sentence tying the demo to
   their stated pain, the link, the label, the expiry date, one question.
6. Log the demo (alias, pain, sent date, expiry, outcome) so follow-up uses
   facts. After expiry, clean up and log the cleanup.

## Walkthrough discipline

- Three minutes maximum: 20 seconds pain, 2 minutes the flow running,
  40 seconds what changes for them and the single next step.
- Narrate the fake data out loud ("these are invented leads") so nobody can
  mistake the demo for a real client system.
- End with one small decision (a short diagnosis call, a fixed-price pilot),
  never a menu of packages.

## Stop conditions

- Stop and do not send if real data slipped in, the label is missing, a
  credential is embedded, or the spec promises a result.
- Stop building if the prospect asks for their real system to be connected
  for free; that is paid delivery, handled by the client-delivery skill.
- Spending on tools, ads or paid accounts for a demo needs the owner's
  explicit approval with the exact cost first.

## Available connectors

- Use `muse.skill_search` for related skills (lead follow-up, privacy shield,
  client delivery) and `muse.connector_search` for sending channels.
