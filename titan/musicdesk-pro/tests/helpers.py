"""Shared fixtures for MusicDesk Pro tests (fictional data only)."""
import os
import sys
from datetime import date, datetime, time, timedelta

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from musicdesk.reports import Reports  # noqa: E402
from musicdesk.services import MusicService  # noqa: E402
from musicdesk.store import Store  # noqa: E402

_counter = [0]


def make_service():
    return MusicService(Store(":memory:"))


def make_reports(service):
    return Reports(service)


def future(days=10, hour=16, minute=0):
    return datetime.combine(date.today() + timedelta(days=days),
                            time(hour=hour, minute=minute))


def future_date(days=10):
    return date.today() + timedelta(days=days)


def past_date(days=10):
    return date.today() - timedelta(days=days)


def unique_phone():
    _counter[0] += 1
    return f"050-{_counter[0]:07d}"


def make_student(service, name=None, instrument="piano", **kwargs):
    _counter[0] += 1
    kwargs.setdefault("guardian_phone", unique_phone())
    return service.add_student(
        name or f"Student {_counter[0]}", instrument=instrument,
        **kwargs)


def make_teacher(service, name=None, instruments=("piano",), **kwargs):
    _counter[0] += 1
    kwargs.setdefault("hourly_rate_cents", 12000)
    return service.add_teacher(
        name or f"Teacher {_counter[0]}",
        instruments=list(instruments), **kwargs)


def make_room(service, name=None, **kwargs):
    _counter[0] += 1
    kwargs.setdefault("capacity", 6)
    kwargs.setdefault("has_piano", True)
    return service.add_room(name or f"Room {_counter[0]}", **kwargs)


def make_plan(service, name=None, **kwargs):
    _counter[0] += 1
    kwargs.setdefault("lessons_included", 10)
    kwargs.setdefault("price_cents", 150000)
    kwargs.setdefault("validity_days", 180)
    return service.add_plan(name or f"Plan {_counter[0]}", **kwargs)


def make_enrolled(service, instrument="piano", credits=10,
                  price_cents=150000, starts_on=None, **plan_kwargs):
    """Student + teacher + room + plan + enrollment, ready to book."""
    student = make_student(service, instrument=instrument)
    teacher = make_teacher(service, instruments=(instrument,))
    room = make_room(service)
    plan = make_plan(service, lessons_included=credits,
                     price_cents=price_cents, **plan_kwargs)
    enrollment = service.enroll(
        student["id"], plan["id"],
        starts_on=starts_on or past_date(1))
    return {"student": student, "teacher": teacher, "room": room,
            "plan": plan, "enrollment": enrollment}


def book(service, ctx, days=10, hour=16, minute=0, **kwargs):
    kwargs.setdefault("room_id", ctx["room"]["id"])
    return service.create_lesson(
        ctx["teacher"]["id"], future(days, hour, minute),
        student_ids=[ctx["student"]["id"]],
        enrollments={ctx["student"]["id"]: ctx["enrollment"]["id"]},
        **kwargs)
