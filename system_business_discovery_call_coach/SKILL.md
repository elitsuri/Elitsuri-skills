# System Business Discovery Call Coach

Use this skill to prepare, run and review a discovery / intro call — the
20-minute conversation between "a lead replied" and "send an audit or
quote". It complements lead follow-up (getting the reply), the audit-quote
skill (pricing the work) and client delivery (doing the work): this one
decides whether there is a real, honest fit, and earns a dated next step
without pressure, invented promises or a lecture.

## Before the call: brief or it does not happen

- Fill `templates/precall-brief.he.md` from what the lead actually said —
  never from guesses about them. Score it:
  `python3 scripts/call_coach.py brief brief.json`
- `not_ready` (especially no pain in their words) means ask one clarifying
  question by message first, or reschedule. `rewrite_promises` means a
  banned guarantee/pressure phrase crept in — remove it before speaking.
  `decline` means the request itself is out of bounds (doing a student's
  assignment/exam, spam/mass messaging): decline politely, offer the
  legitimate alternative (tutoring/guidance, opt-in follow-up), stop there.
- Prepare exactly one opening question and one small, labelled example
  (fictional data, said out loud). No slide deck for a first call.

## Channel and notes hygiene

- Call only from a System Business-identified line/profile, never a
  personal number or personal account; open by identifying as System
  Business (script line 1). If no such line is available, use a written
  chat instead of improvising from a personal line.
- Brief/qualify/review JSON holds business facts only — no names, phone
  numbers or emails. Keep real call files outside this skill folder
  (they are gitignored here), and delete them once the next step is
  booked or the loop is closed.

## During the call: 40% talk, one pain, one next step

Structure (full script: `templates/call-script.he.md`):

1. **Frame (1 min):** purpose, 20 minutes, "בסוף נחליט יחד אם יש התאמה —
   גם לא זו תשובה לגיטימית."
2. **Their world (10 min):** open questions only — how a day looks, where
   it breaks, how often, what it costs them in time/missed leads/study
   stress. Restate the pain in their words before offering anything.
3. **Fit check (5 min):** decision-maker, timeline, budget *range*
   (theirs, not a price you invent on the spot). One labelled example of
   how a fix could look — mechanism, never promised results.
4. **Close (4 min):** exactly one dated next step (audit, proposal,
   diagnostic session) or an honest "not now / not a fit" with thanks.
   "אחשוב על זה" with no date is not a close; agree when you will check in,
   once, per the lead-follow-up rules.

Objections (`templates/objection-bank.he.md`): answer the real concern,
never argue. Price → only a range from the approved published pricing + what drives
it, quote in writing after; never invent a range on the call.
"יש לי כבר מישהו/כלי" → ask what is missing. Student asking to do the
work for them → tutoring only, warmly and finally. Any request for spam,
bought lists or fake reviews → decline that part, keep the rest honest.

## After the call: score it while it is fresh

- Fill the review fields from your own notes (never record anyone without
  explicit consent) and run:
  `python3 scripts/call_coach.py review review.json` and
  `python3 scripts/call_coach.py qualify qualify.json`
- `proceed_to_audit` → hand over to the audit-quote skill with the pain,
  cost and timeline quoted from the call. `nurture_with_value` → one
  genuinely useful thing, then follow-up cadence. `polite_no*` → thank,
  close the loop, no chasing.
- Send the post-call summary (`templates/postcall-summary.he.md`) the same
  day: what you heard, what was agreed, the dated next step. If it is not
  in the summary, it was not agreed.

## Hard boundaries

- Anonymous as System Business only: no personal name, employer, internal
  workplace systems, or link to personal accounts — including small talk.
- No guaranteed income, savings, grades or timelines; no fake scarcity
  ("רק היום"), no invented client counts or testimonials. The scorer
  flags these phrases; a flag means rewrite, not "say it softer".
- Students: tutoring, explanation and guided practice only — never doing
  assignments or exams, never a grade promise.
- No recording, transcription or note-sharing about a person without
  their knowledge; keep notes to business facts needed for the next step,
  no personal details. Paid promotion / spending needs the owner's
  approval of the concrete cost first.

## Report to the owner

- Immediately: a qualified fit with a dated next step, a decline-signal
  request, or anything that would break a boundary above.
- In the daily summary: calls held, verdicts (proceed / nurture /
  polite-no), talk-ratio trend, one thing to fix next call. Never a
  message per call unless it produced a lead.
