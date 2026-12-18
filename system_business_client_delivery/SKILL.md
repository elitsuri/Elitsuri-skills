# System Business Client Delivery

Use this skill after a business client says yes: onboarding, access,
building an automation/website/dashboard, QA, client acceptance (UAT),
go-live, handover, training and the support window. It complements the
audit-and-quote skill (which prices the work) and lead follow-up (which
wins the reply): this one delivers what was sold, without scope creep,
leaked credentials or a go-live nobody approved.

## Freeze the deal before you build

- Restate the sold scope in one page (`templates/kickoff-scope.he.md`):
  deliverables, what is explicitly out of scope, price, payment
  milestones, timeline and who approves. No approved scope, no build.
- Every later request is classified in writing: in scope, small goodwill
  (logged, capped), or a paid change with its own mini-quote. Never
  silently absorb a second project into the first.
- Keep all client material anonymous as System Business: no owner's
  real name, employer or internal workplace systems, and no visible link
  to personal accounts.
- Never invent results, testimonials or client names. A testimonial is
  requested only after real delivery, quoted verbatim, used only with
  written permission.

## Collect access like a professional, never like a password

- Ask for the least access that works (`templates/access-request.he.md`):
  a dedicated user, an API key with limited scopes, or a shared folder —
  never the client's personal password, and never credentials in chat,
  email or the project file.
- Record only *that* access was granted, by which method and when, plus
  how it is revoked at handover. The secret itself lives in the
  provider's own vault/connection flow.
- Work on test/sample data until UAT. Real customer data enters only at
  go-live, with the client's written OK, and test records are cleaned
  up and counted before launch.
- If a client sends a password anyway: do not use it, tell them to
  rotate it, and switch to a proper access method.

## Build in visible milestones

- One project file per client (format: `examples/project.example.json`),
  checked with `scripts/delivery_tracker.py`. Milestones have an owner
  (us/client), a due date and a status; blocked items name the blocker.
- Show progress, do not just report it: a short demo or screenshot at
  each milestone beats a long status paragraph. Label every demo with
  sample data as an example.
- Internal QA before the client ever sees it: happy path, empty input,
  duplicate run, wrong input, and "what happens when the external
  service is down". An automation that can double-send, double-charge or
  delete needs an idempotency guard and a dry-run mode.
- Keep a rollback: export/backup of the previous state and one written
  sentence on how to undo the launch. No backup, no go-live.

## UAT is a signature, not a vibe

- Give the client a short acceptance checklist in Hebrew
  (`templates/uat-signoff.he.md`): each deliverable, how to test it in
  two minutes, pass/fail. Fixes from UAT are logged against the scope.
- Go-live requires all gates green in the tracker: scope approved,
  deposit paid, secure access, internal QA done, backup + rollback
  ready, UAT signed, final-payment terms clear. The tracker exits
  non-zero while any gate is red — believe it.
- Launch in a quiet window, watch the first real runs, and confirm the
  first real outcome to the client the same day.

## Hand over so the client can run it without you

- Handover pack: one-page "how it works", a short training video or
  call, where things live, how to pause/stop the automation, what an
  error looks like and who to contact (`templates/handover.he.md`).
- Revoke or transfer every access deliberately: the client owns their
  accounts, keys and data. Nothing stays connected "just in case"
  without written agreement.
- Define the support window in writing: length, what counts as a bug
  (free) vs a change (paid), response time, and the paid care plan
  offered after it ends.
- Close the loop: final invoice per the milestones, a short results
  summary using only measured numbers, testimonial request, and one
  concrete next-step offer. Then archive the project file.

## Report to the owner

- Immediately: a blocked milestone waiting on the client, any request
  for credentials/data that breaks the rules above, scope creep above
  the goodwill cap, or a failed go-live.
- In the daily summary: milestones completed, next milestone and date,
  payments due. Never a message per small step.
