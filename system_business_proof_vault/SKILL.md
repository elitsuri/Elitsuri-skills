# System Business Proof Vault

Use this skill when finished work could become marketing proof — a case
study, testimonial, results post or proposal evidence — and it must be
earned, not invented. Proof is an asset with a consent record, a source
for every number, and an expiry date. No consent, no proof.

## The one rule

Publish proof only when these hold: **written consent** for the exact
channels (with expiry and a reference to where it is kept), **verified
metrics** (source + period for every number), **anonymization review**,
and — when a quote is used — its **exact-approved text**. A quote is
optional; an unapproved one is forbidden. The gate in
`scripts/proof_vault.py` is fail-closed: one blocker means do not publish,
whatever the score.

## Collect proof at the right moment

- Ask at delivery/handover, when the client just saw the work run — not
  weeks later from memory. One short ask (template in `templates/`), one
  gentle reminder after a week, then stop. Never trade a discount for a
  positive quote; a bought testimonial is a fabricated one.
- Consent is written, specific and revocable: which channels, whether a
  name may be used (default: anonymous), the exact quote text, and an
  expiry date (default 12 months). Verbal "sure, post it" is a lead to
  written consent, never a substitute.
- Student track: proof may describe guidance and progress only. Never
  imply assignments, projects or exams were done for the student, and
  never publish a grade the student did not agree in writing to share.

## Numbers discipline

- Every metric carries `before`, `after`, `source` and `period`. A number
  without a source the client confirmed is a claim, not a metric — cut it
  or label the post as describing the work only, with no outcome.
- Compare like with like: same period length, same definition. State the
  period in the post when a number appears.
- Banned language, always: guaranteed results, "100%", "best", "#1",
  and their Hebrew equivalents. The validator blocks them; do not work
  around the validator by rephrasing the same promise.
- One client's result is never a promise to the next. Frame as "what
  happened here, in this period", never "what you will get".

## Anonymity and privacy

- Default `name_use` is `anonymous`: alias by sector ("מרפאת שיניים"),
  no business name, no owner name, no screenshots with identifiers, no
  contact details in text, filenames or metadata.
- The brand itself stays anonymous too: no owner's real name, employer
  or personal accounts anywhere in the proof asset. Run the privacy
  shield check before publishing.
- If a client agrees to be named, that agreement is in the consent
  record with the exact name form. Anything beyond it is a new consent.

## Lifecycle

1. Create the entry (`examples/proof.example.json` shape) at handover.
2. Run `scripts/proof_vault.py gate <file> --channel <channel>`.
   Below 80, any blocker, or a channel outside the consent:
   fix the missing piece or do not publish. Never publish "meanwhile".
3. Publish only on consented channels; log each placement in
   `published_log` (channel, date) so revocation can find them all.
4. Watch expiry: renew consent before it lapses or take the asset down.
   The validator warns 30 days ahead.
5. Revocation is immediate and total: remove from every logged channel,
   confirm removal to the client in writing, keep only the consent
   record itself. No arguing, no "but it performs well".

## Stop conditions

- Stop if consent is verbal, expired, revoked, or for other channels.
- Stop if a metric's source cannot be shown, a quote was edited after
  approval, or identifiers survive anonymization review.
- Stop if the client hesitates. A hesitant yes is a no; thank them and
  move on. The relationship is worth more than the post.

## Available connectors

- Use `muse.skill_search` for related skills (client delivery, privacy
  shield, reel hook lab) and `muse.connector_search` for publishing
  channels.
