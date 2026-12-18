# Student Tutoring Diagnostic Plan

Use this skill when a student lead needs a level diagnosis, when building a lesson plan for tutoring in Python, C, C++, SQL, Power BI or Arena, when preparing a tutoring session, or when reporting progress and renewing a lesson package.

## Keep the boundary first

- Offer tutoring and guidance only. Explain concepts, work a similar example together, and review a draft the student wrote. Never write an assignment, exam answer or submittable code instead of the student.
- Ask the student to show their own attempt, a specific question or the exact point where they got stuck before you help.
- Never help during a live exam and never promise a grade or a pass.
- State the boundary up front in the diagnostic summary, and record what was explained and what the student completes alone.
- When a student insists on a done assignment, repeat the boundary once calmly, offer a teaching session or draft review, and stop the engagement politely if the pressure continues. Use `templates/refusal-boundary.he.md`.

## Run the diagnostic in 20 to 30 minutes

- Open with five minutes on the goal, the deadline, where the student gets stuck, what they already tried and how they learn best. Send `templates/pre-diagnostic-questionnaire.he.md` before the session when time is short.
- Give three short graded tasks per core topic. Start basic, move up only after success, and record the error type, not only right or wrong. The error types are missing knowledge, misunderstanding, calculation slip and misreading the question.
- Prefer reading existing code, fixing a small bug and building one small piece from scratch over a test format. Note what the student does alone, where they stall and which hint releases them.
- Close with five minutes of reflection. Present strengths, gaps and the proposed plan, and ask whether the picture feels accurate before you price anything.

## Score every topic from 0 to 3

- Score 0 when there is no base and the topic needs building from the ground up.
- Score 1 when the base is partial and the student succeeds with guidance but fails alone.
- Score 2 when the student solves independently with small mistakes and needs polish and varied practice.
- Score 3 when the student solves and explains, including edge cases. Skip it or go deeper.
- Mark a topic as a foundation topic when other topics depend on it, and mark it exam soon when it appears in a near exam. Both flags raise its priority.
- Record scores with `scripts/tutor_tracker.py` in a local JSON file per student, using an anonymous student id. Never store a real name, phone, email or institution in the tracker or in examples.

## Turn gaps into a prioritized plan

- Rank gaps by priority. Priority is the gap to 3 times 10, plus 5 for a foundation topic, plus 4 for an exam soon topic, with the topic name as the tie breaker so the order is stable.
- The priority formula is the only arbiter of order. As a rough picture, foundation topics scored 0 or 1 and plain topics scored 0 lead, then topics scored 1, then polish topics scored 2.
- Give each 60 minute lesson one main gap topic plus a short mixed review of an earlier topic. Follow the lesson shape in `docs/protocol.md`.
- Recommend a number of lessons from the ranked gaps, not from a sales target. Say which topics each lesson covers and what the student will be able to do alone after it.
- Present the plan with `templates/diagnostic-summary.he.md` and `templates/lesson-plan.he.md`. Keep the tone personal, encouraging and professional, with no pressure and no grade promises.

## Schedule spaced reviews

- Review every taught topic at growing intervals of 1, 3, 7, 14 and 30 days.
- Reset the interval to 1 day when a review scores 0 or 1. Move one rung up at score 2 and two rungs up at score 3, capped at 30 days.
- Open each lesson with a warm up question from an earlier topic. When a review fails, strengthen that topic instead of advancing.
- Check due and overdue reviews before planning the next lesson. An overdue review stays visible as overdue, never silently dropped.

## Track progress and renew honestly

- Log every session with its date, topic, duration and outcome. A duplicate log of the same date, topic and duration is rejected, not stored twice.
- Re-run a short diagnostic after every 3 to 4 lessons and update the scores. A topic that improves to 2 or more at a re-diagnostic leaves the main plan and moves to review only. A topic scored 2 at the first diagnostic stays in the plan as polish, after the 0 and 1 gaps.
- Measure progress as level movement per topic, plus solving time and number of hints needed. Falling time and hints mean real learning. A grade alone is not the measure.
- Send a progress update from the tracker report when a package nears its end. Base a renewal or expansion offer only on recorded gaps and recorded progress, never on invented results.
- Ask for feedback and referrals only after recorded progress exists, and keep every example and testimonial labeled and consented.
