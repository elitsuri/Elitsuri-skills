# Proof Vault protocol

## Entry record
One JSON object per proof asset (see `examples/proof.example.json`):
`id`, `alias` (sector alias by default), `track` (`business`|`student`),
`work_summary`, `consent`, `quote`, `metrics[]`, `anonymization`,
`claims[]`. Keep the record with the client file, not in public repos —
the example in this skill is fictional.

## Consent record
- `status`: `written` is the only publishable value. `verbal` and
  `none` block; `revoked` blocks and triggers removal everywhere.
- `channels`: subset of `instagram`, `facebook`, `landing`, `proposal`,
  `whatsapp_status`. Publishing outside the list needs new consent.
- `name_use`: `anonymous` (default), `first_name`, `business_name`,
  `full` — exactly as agreed, nothing beyond it.
- `expires`: ISO date, default 12 months from consent; required. The
  validator warns 30 days before and blocks after. `date` is required,
  must not be in the future, and `evidence_ref` must say where the
  written consent is kept.
- `approved_name_exact`: required whenever `name_use` is not
  `anonymous`; the entry's `alias` must match it exactly.
- `grade_share_approved`: student track only; required before any
  grade metric may be published.

## Metrics
Each metric: `label`, `before`, `after`, `source`, `period`. The source
is something the client confirmed (their export, their dashboard, a
shared sheet) — not the builder's impression. Periods must be comparable
(same length, same definition) and are stated wherever the number is
published.

## Quote
`approved_text_exact: true` only when the client approved that exact
wording. Light edits after approval reset it to false until re-approved.
Never assemble a quote from fragments of a conversation.

## Scoring and gate
Consent 25 · verified metrics 25 · approved quote 20 · anonymization
20 · channels 10. Publish gate: score ≥ 80 **and** zero blockers.
`scripts/proof_vault.py gate <file>` exits 2 when the gate fails.

Numeric claims must match a verified metric's before/after value, and
multiplier language ("doubled", "שולשו") is blocked outright — say the
two numbers and the period instead. Metric `label`/`source`/`period`
are scanned like any published text. `published_log` entries must stay
inside the consented channels; `gate --channel <channel>` checks the
channel about to be used.

## Blockers (fail-closed)
Missing id/alias/work summary · invalid track · consent not written,
revoked or expired · no/unknown channels · invalid name_use · quote
without exact approval · metric missing label/before/after/source/
period · anonymization unreviewed, or anonymous without confirmed
identifier removal · banned promise phrases · email/phone in text ·
student proof implying work done for the student.

## Revocation
On revocation: set `status: revoked`, remove the asset from every
logged channel the same day, send the written removal confirmation
(`templates/removal-confirmation.he.md`), and keep only the consent
record. Do not re-ask for at least six months, and only if the
relationship is active again.

## Asking discipline
Ask once at handover, remind once after a week, then stop. No discount
for a positive quote, no script the client must copy verbatim (offer a
draft they can edit freely — the approved text is theirs), no pressure
when they hesitate.
