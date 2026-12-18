# Student Tutoring Diagnostic Plan

A professional skill project that diagnoses a student's knowledge gaps in a
20 to 30 minute session and builds a personalized tutoring, practice and
progress tracking plan. For tutoring and guidance only, never doing
assignments or exams instead of the student. Hebrew version: `README.he.md`.

## What it does

- Runs a low stress diagnostic: graded short tasks, error types, and what
  hint releases the student, instead of a test score.
- Scores every topic 0 to 3 and ranks gaps by a stable priority formula that
  lifts foundation topics and exam soon topics.
- Turns ranked gaps into 60 minute lessons, each with one main topic and a
  short mixed review.
- Schedules spaced reviews on a 1, 3, 7, 14, 30 day ladder that resets on a
  weak review and stretches on a strong one.
- Tracks sessions and progress so renewal offers rest on recorded gaps and
  recorded progress, with a clear ethical boundary and a polite refusal
  template.

## Structure

- `SKILL.md` — the skill definition loaded by the agent.
- `skill.yaml` — skill metadata.
- `scripts/tutor_tracker.py` — local JSON tracker: init, assess, gaps, plan,
  log-session, due, report. No network, anonymous student id only.
- `templates/` — Hebrew templates: diagnostic invite, questionnaire,
  diagnostic summary, lesson plan, practice task, session summary, reminder,
  progress update, feedback request, closing summary, refusal boundary.
- `docs/protocol.md` — the full diagnostic and tutoring protocol.
- `examples/student.example.json` — fictional example tracker.
- `tests/test_tutor_tracker.py` — unit tests for scoring, priority, review
  intervals, duplicate logs and corrupt file handling.

## Quick start

```bash
python3 scripts/tutor_tracker.py --file examples/student.example.json gaps
python3 scripts/tutor_tracker.py --file examples/student.example.json plan --sessions 4
python3 scripts/tutor_tracker.py --file examples/student.example.json report
python3 -m unittest discover -s tests
```

## Rules in short

Score 0 to 3 per topic. Priority is the gap to 3 times 10, plus 5 for a
foundation topic, plus 4 for an exam soon topic. Review intervals are 1, 3,
7, 14 and 30 days, reset at score 0 or 1. Re-diagnose after every 3 to 4
lessons. Tutoring and guidance only, no grade promises, no personal details
in trackers or examples.

## License

MIT. See `LICENSE`.
