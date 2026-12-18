# Protocol — scoring model and verdicts

## Brief (`brief`)

Seven fields: `track`, `pain_in_their_words`, `current_process`,
`cost_of_problem`, `decision_maker`, `timeline`,
`one_question_to_ask_first`. Score = share present. Verdicts, in order:

1. `decline` — a decline signal appears anywhere (assignment/exam
   outsourcing, spam, bought lists). Decline that request, offer the
   legitimate alternative, do not proceed as if it were a normal call.
2. `rewrite_promises` — a banned guarantee/pressure phrase appears.
3. `not_ready` — pain missing, or score < 70. Ask one clarifying
   question first; do not improvise a pain for them.
4. `ready` — dial.

## Qualify (`qualify`)

Points: pain severity (1-5 ×10), frequency (≤10/week ×2), decision-maker
present (15), budget range known (10), timeline ≤8 weeks (10), fit
(good 15 / partial 5). `fit: none` or a decline signal short-circuits to
`polite_no` regardless of points — a big pain we cannot honestly solve is
still a no. ≥75 `proceed_to_audit` (student track: `proceed_to_diagnostic`), 50-74 `nurture_with_value`,
<50 `polite_no_for_now`.

## Review (`review`)

Starts at 100. Deductions: talk >60% −30 (>45% −15), fewer than 5 open
questions −20, pain not restated in their words −20, no dated next step
−25, banned phrase used −40. ≥80 `strong`, 50-79 `fixable`,
<50 `rework_before_next_call`.

## Boundaries the scorer cannot see (human/agent checklist)

- Anonymity: no personal name, employer, internal systems, personal
  account links — including "small talk" and caller-ID/profile leakage.
- Consent: no recording/transcription without explicit consent; notes
  hold business facts only, never personal details.
- Honesty: examples labelled fictional out loud; ranges instead of
  invented prices; results described as mechanisms, never promised.
- Students: tutoring/guidance only. Spam/fake-review requests: decline
  that part explicitly.
