#!/usr/bin/env python3
"""Local tracker for student tutoring diagnostics.

One JSON file per student, anonymous id only. No network, no secrets.
Scores are 0 to 3 per topic. Review intervals follow the ladder
1, 3, 7, 14, 30 days: reset to 1 at score 0 or 1, one rung up at
score 2, two rungs up at score 3, capped at 30.
"""
import argparse
import json
import os
import sys
import tempfile
from datetime import date, timedelta

LADDER = [1, 3, 7, 14, 30]


def parse_date(text):
    return date.fromisoformat(text)


def next_interval(current, score):
    if score <= 1:
        return 1
    idx = LADDER.index(current) if current in LADDER else 0
    step = 1 if score == 2 else 2
    return LADDER[min(idx + step, len(LADDER) - 1)]


def priority(topic):
    value = (3 - topic["score"]) * 10
    if topic.get("foundation"):
        value += 5
    if topic.get("exam_soon"):
        value += 4
    return value


def ranked_gaps(data, max_score=2):
    gaps = [
        (name, t) for name, t in data["topics"].items() if t["score"] <= max_score
    ]
    return sorted(gaps, key=lambda item: (-priority(item[1]), item[0]))


def load(path):
    if not os.path.exists(path):
        raise SystemExit(f"tracker file not found: {path} (run init first)")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise SystemExit(
            f"tracker file is corrupt and was not overwritten: {path} ({exc})"
        )
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("topics"), dict)
        or not isinstance(data.get("sessions"), list)
        or "student_id" not in data
        or "subject" not in data
    ):
        raise SystemExit(
            f"tracker file has an unexpected shape and was not changed: {path}"
        )
    return data


def save(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def cmd_init(args):
    if "@" in args.student_id or " " in args.student_id:
        raise SystemExit("student id must be anonymous, like student-001")
    if os.path.exists(args.file) and not args.force:
        raise SystemExit(f"refusing to overwrite existing file: {args.file}")
    data = {
        "student_id": args.student_id,
        "subject": args.subject,
        "goal": args.goal or "",
        "created_at": (args.date or date.today()).isoformat(),
        "topics": {},
        "sessions": [],
    }
    save(args.file, data)
    print(f"created tracker for {args.student_id} ({args.subject})")


def cmd_assess(args):
    if args.score not in (0, 1, 2, 3):
        raise SystemExit("score must be an integer from 0 to 3")
    data = load(args.file)
    when = args.date or date.today()
    topic = data["topics"].get(args.topic, {"history": []})
    interval = next_interval(topic.get("interval_days", 1), args.score)
    foundation = topic.get("foundation", False)
    if args.foundation:
        foundation = True
    if args.no_foundation:
        foundation = False
    exam_soon = topic.get("exam_soon", False)
    if args.exam_soon:
        exam_soon = True
    if args.no_exam_soon:
        exam_soon = False
    topic.update(
        score=args.score,
        foundation=bool(foundation),
        exam_soon=bool(exam_soon),
        last_assessed=when.isoformat(),
        interval_days=interval,
        next_review=(when + timedelta(days=interval)).isoformat(),
    )
    topic.setdefault("history", []).append(
        {"date": when.isoformat(), "score": args.score, "note": args.note or ""}
    )
    data["topics"][args.topic] = topic
    save(args.file, data)
    print(
        f"{args.topic}: score {args.score}, next review {topic['next_review']}"
    )


def cmd_gaps(args):
    if args.max_score not in (0, 1, 2, 3):
        raise SystemExit("max-score must be from 0 to 3")
    data = load(args.file)
    gaps = ranked_gaps(data, args.max_score)
    if not gaps:
        print("no gaps at or below the requested score")
        return
    for name, t in gaps:
        flags = []
        if t.get("foundation"):
            flags.append("foundation")
        if t.get("exam_soon"):
            flags.append("exam-soon")
        suffix = f" [{', '.join(flags)}]" if flags else ""
        print(f"{name}: score {t['score']}, priority {priority(t)}{suffix}")


def cmd_plan(args):
    if args.sessions < 1:
        raise SystemExit("sessions must be at least 1")
    data = load(args.file)
    gaps = [name for name, _ in ranked_gaps(data)]
    if not gaps:
        print("no gaps to plan; run a diagnostic first")
        return
    for i in range(args.sessions):
        main = gaps[i % len(gaps)]
        review = gaps[(i - 1) % len(gaps)] if i > 0 else None
        line = f"lesson {i + 1}: main topic {main}"
        if review and review != main:
            line += f", warm-up review {review}"
        print(line)


def cmd_log_session(args):
    if args.duration < 1:
        raise SystemExit("duration must be positive")
    data = load(args.file)
    when = (args.date or date.today()).isoformat()
    for s in data["sessions"]:
        if (
            s["date"] == when
            and s["topic"] == args.topic
            and s["duration_min"] == args.duration
        ):
            raise SystemExit("duplicate session log rejected")
    data["sessions"].append(
        {
            "date": when,
            "topic": args.topic,
            "duration_min": args.duration,
            "outcome": args.outcome or "",
        }
    )
    save(args.file, data)
    print(f"logged session {when} {args.topic} {args.duration} min")


def cmd_due(args):
    data = load(args.file)
    when = args.date or date.today()
    due = [
        (t["next_review"], name)
        for name, t in data["topics"].items()
        if t.get("next_review") and parse_date(t["next_review"]) <= when
    ]
    if not due:
        print("no reviews due")
        return
    for review_date, name in sorted(due):
        label = "overdue" if parse_date(review_date) < when else "due"
        print(f"{name}: review {label} since {review_date}")


def cmd_report(args):
    data = load(args.file)
    topics = data["topics"]
    counts = {score: 0 for score in range(4)}
    for t in topics.values():
        counts[t["score"]] += 1
    print(f"student {data['student_id']} subject {data['subject']}")
    print(f"topics assessed: {len(topics)}")
    for score in range(4):
        print(f"score {score}: {counts[score]} topics")
    print(f"sessions logged: {len(data['sessions'])}")
    if len(data["sessions"]) >= 3:
        print("reminder: re-diagnose briefly every 3 to 4 lessons")
    gaps = ranked_gaps(data)
    if gaps:
        print("top gaps: " + ", ".join(name for name, _ in gaps[:3]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, help="tracker JSON path")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init")
    p.add_argument("--student-id", required=True, help="anonymous id only")
    p.add_argument("--subject", required=True)
    p.add_argument("--goal")
    p.add_argument("--date", type=parse_date)
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("assess")
    p.add_argument("--topic", required=True)
    p.add_argument("--score", required=True, type=int)
    p.add_argument("--foundation", action="store_true")
    p.add_argument("--no-foundation", action="store_true")
    p.add_argument("--exam-soon", action="store_true")
    p.add_argument("--no-exam-soon", action="store_true")
    p.add_argument("--note")
    p.add_argument("--date", type=parse_date)
    p.set_defaults(func=cmd_assess)

    p = sub.add_parser("gaps")
    p.add_argument("--max-score", type=int, default=2)
    p.set_defaults(func=cmd_gaps)

    p = sub.add_parser("plan")
    p.add_argument("--sessions", type=int, required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("log-session")
    p.add_argument("--topic", required=True)
    p.add_argument("--duration", type=int, default=60)
    p.add_argument("--outcome")
    p.add_argument("--date", type=parse_date)
    p.set_defaults(func=cmd_log_session)

    p = sub.add_parser("due")
    p.add_argument("--date", type=parse_date)
    p.set_defaults(func=cmd_due)

    p = sub.add_parser("report")
    p.set_defaults(func=cmd_report)

    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
