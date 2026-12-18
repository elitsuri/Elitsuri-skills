# Hebrew Reel Hook Lab

Use this skill to create short Hebrew Reels/videos for System Business:
one pain, one proof, one CTA. It complements the publishing-limits skill
(how much may be posted) and lead follow-up (what happens after a reply):
this one decides *what the first three seconds say* and whether the reel
earned another version. A reel that gets likes but no saves, profile
clicks or qualified messages is entertainment, not marketing.

## Start from a pain, never from a tool

- Pick one track and one pain in the customer's words. Business: leads
  falling between WhatsApp and a spreadsheet, slow quotes, repeated
  manual copying, no follow-up. Student: stuck on loops/SQL before an
  exam, not understanding the material, needing guided practice.
- One reel = one pain + one concrete demo/example + one CTA. "5 AI tools"
  with no pain and no CTA is not a reel, it is filler; do not publish it.
- Hypothetical examples are labelled as examples. Never invent results,
  client counts, savings, testimonials or income/grade promises.

## Write hooks that stop the scroll in 3 seconds

- Generate 10 hooks per pain from `docs/hook-formulas.he.md` (pain+mistake,
  direct question, before/after, myth, checklist, student un-stuck).
  Spoken Hebrew, one sentence, ideally 3-9 words, hook spoken *and* shown
  as large on-screen text, no intro and no logo first.
- Score the batch with `scripts/hook_lab.py score` before producing
  anything. Below the publish bar, rewrite — do not film a weak hook
  hoping editing will save it. A banned promise or an exact duplicate of
  a previous hook blocks publication.
- Rotate against fatigue: do not repeat the same pain/hook twice in one
  day; alternate business/student tracks and formats (screen demo, text
  on video, question-answer). Respect the platform's daily limits and
  stop on any account restriction — cadence never overrides a limit.

## Script: 20-35 seconds, captions built in

- 0-3s hook; 3-10s the problem in the customer's words with one concrete
  example; 10-25s the fix in three short steps with a visual demo;
  25-35s one-sentence summary + the single CTA.
- Captions: 3-5 words per chunk, at most 2 lines, large bold high-contrast
  text inside the safe zone (never under buttons or the caption). Plain
  spoken Hebrew, active verbs, digits for numbers, English only for known
  terms (WhatsApp, Make, n8n). Nikud only on a genuinely ambiguous word.
- Exactly one CTA, a keyword: "כתבו 'אוטומציה' / 'חונכות' בתגובות או
  בפרטי, ונבדוק יחד מה מתאים לכם." Two CTAs = no CTA.

## Explainer format: 60-90 seconds, one animated scene

At least one explainer per week at reference scale (owner request
2026-12-18): a single dark 3D animated scene (deep blue, cyan/emerald
glow, no gold) that visualizes one complex idea — an automation, an
agent team, a lead pipeline — with anonymous avatars only, smooth
camera movement, full Hebrew narration and large on-screen captions
(3-6 words per chunk, synced to speech, safe zone). Structure:
0-3s hook question; 3-15s the problem/idea; 15-55s the mechanism
step by step in the scene; 55-75s an honest limitation or caution;
one keyword CTA at the end. Style and structure may be inspired by
reference reels; never copy their content, characters, text or
specific metaphor. Full guidelines:
`~/workspace/goals/ai-5-000/hidden_files/video-style-guidelines.md`.

## Hard boundaries (no exceptions for a good hook)

- Anonymous as System Business only: no personal name, identifiable face,
  employer, internal workplace systems, or link to personal accounts.
- Students get tutoring, explanation and guided practice only — never
  doing assignments or exams for them, never a grade promise.
- No spam: no mass messages, repeated comments, irrelevant tags, or
  posting against group/platform rules. Paid promotion needs the owner's
  approval of the concrete cost first.

## Measure leads, then decide A/B honestly

- Log every reel (`templates/ab-log.he.md`): hook, pain, CTA, views,
  average watch/completion, saves+shares, profile clicks, messages and
  *qualified* leads — compared per 1,000 views, not raw counts.
- A/B changes one variable only (hook, opening caption, or CTA), in
  similar conditions, decided after 48-72 hours. No winner before the
  pre-set minimum (default 1,000 views per variant); 3 leads vs 2 is not
  a win. `scripts/hook_lab.py ab` enforces this: small samples return
  "inconclusive", not a fake champion.
- Promote hooks that brought qualified leads, retire hooks that only
  brought likes, and re-test a winner once before calling it a formula.

## Report to the owner

- Immediately: a qualified lead or a significant comment, any platform
  restriction, or a hook that would break a boundary above.
- In the daily summary: reels published, best hook by qualified leads
  per 1,000 views, what was learned, tomorrow's pain rotation. Never a
  message per publication.
