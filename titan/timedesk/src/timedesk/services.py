"""Business operations for TimeDesk: clients, projects, the timer state
machine, manual entries, dashboard, alerts, and demo seed data.

The timer is a two-state machine persisted in the store::

    idle --start--> running --stop--> idle   (stop writes a time entry)
                        |
                        +--discard--> idle   (no entry is written)

Starting while running is a :class:`StateError` unless ``switch=True``,
which stops the current timer (writing its entry) and starts the new
one at the same instant. Stopping or discarding while idle is a
:class:`StateError`.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Callable, Optional

from .domain import (
    DEFAULT_LONG_TIMER_HOURS,
    DEFAULT_WORKDAY_ALERT_TIME,
    DEFAULT_WORKDAYS,
    MAX_MANUAL_SECONDS,
    MAX_TIMER_SECONDS,
    Alert,
    billable_seconds,
    ensure_aware,
    entry_amount,
    evaluate_alerts,
    format_duration,
    hours_decimal,
    parse_clock,
    parse_date,
    parse_datetime,
    parse_rate,
    validate_description,
    validate_email,
    validate_month,
    validate_name,
    validate_rounding_minutes,
    week_start_sunday,
)
from .errors import ConflictError, StateError, ValidationError
from .store import Store

__all__ = ["TimeDeskService", "SETTING_KEYS"]

SETTING_KEYS = ("long_timer_hours", "workday_alert_time", "workdays")


def _now_local() -> datetime:
    return datetime.now().astimezone()


class TimeDeskService:
    def __init__(self, store: Store, clock: Optional[Callable[[], datetime]] = None):
        self.store = store
        self._clock = clock or _now_local

    def now(self) -> datetime:
        return ensure_aware(self._clock())

    def _resolve_at(self, at) -> datetime:
        return self.now() if at is None else parse_datetime(at)

    # -- settings ---------------------------------------------------------
    def get_settings(self) -> dict:
        raw = self.store.all_settings()
        workdays_raw = raw.get("workdays")
        if workdays_raw:
            workdays = tuple(int(d) for d in workdays_raw.split(",") if d != "")
        else:
            workdays = DEFAULT_WORKDAYS
        return {
            "long_timer_hours": Decimal(
                raw.get("long_timer_hours", str(DEFAULT_LONG_TIMER_HOURS))
            ),
            "workday_alert_time": raw.get(
                "workday_alert_time", DEFAULT_WORKDAY_ALERT_TIME
            ),
            "workdays": workdays,
        }

    def set_setting(self, key: str, value) -> str:
        if key not in SETTING_KEYS:
            raise ValidationError(
                f"unknown setting {key!r}; known: {', '.join(SETTING_KEYS)}"
            )
        if key == "long_timer_hours":
            try:
                hours = Decimal(str(value))
            except Exception:
                raise ValidationError("long_timer_hours must be a number") from None
            if not hours.is_finite() or hours <= 0 or hours > 24:
                raise ValidationError("long_timer_hours must be in (0, 24]")
            stored = str(hours.normalize()) if hours == hours.to_integral() else str(hours)
        elif key == "workday_alert_time":
            stored = parse_clock(str(value)).strftime("%H:%M")
        else:  # workdays: comma list of weekday numbers Mon=0..Sun=6
            try:
                days = [int(d) for d in str(value).split(",") if d.strip() != ""]
            except ValueError:
                raise ValidationError(
                    "workdays must be comma-separated numbers 0-6 (Mon=0..Sun=6)"
                ) from None
            if not days or any(d < 0 or d > 6 for d in days):
                raise ValidationError("workdays must be numbers 0-6 (Mon=0..Sun=6)")
            stored = ",".join(str(d) for d in sorted(set(days)))
        self.store.set_setting(key, stored)
        return stored

    # -- clients & projects ----------------------------------------------
    def add_client(self, name, email=None, notes="") -> dict:
        name = validate_name(name, "client name")
        email = validate_email(email)
        notes = validate_description(notes, max_len=1000)
        if self.store.find_client_by_name(name):
            raise ConflictError(f"client {name!r} already exists")
        client_id = self.store.add_client(
            name, email, notes, self.now().isoformat()
        )
        return self.store.get_client(client_id)

    def list_clients(self, include_archived: bool = False) -> list[dict]:
        return self.store.list_clients(include_archived)

    def add_project(self, client_id, name, hourly_rate, rounding_minutes=0) -> dict:
        client = self.store.get_client(int(client_id))
        if client["archived"]:
            raise ValidationError(f"client {client['name']!r} is archived")
        name = validate_name(name, "project name")
        rate = parse_rate(hourly_rate)
        rounding = validate_rounding_minutes(rounding_minutes)
        if self.store.find_project_by_name(client["id"], name):
            raise ConflictError(
                f"project {name!r} already exists for client {client['name']!r}"
            )
        project_id = self.store.add_project(
            client["id"], name, rate, rounding, self.now().isoformat()
        )
        return self.store.get_project(project_id)

    def list_projects(self, client_id=None, include_archived: bool = False) -> list[dict]:
        return self.store.list_projects(
            int(client_id) if client_id is not None else None, include_archived
        )

    def update_project_rate(self, project_id, hourly_rate) -> dict:
        rate = parse_rate(hourly_rate)
        self.store.update_project_rate(int(project_id), rate)
        return self.store.get_project(int(project_id))

    # -- timer state machine ----------------------------------------------
    def timer_status(self, at=None) -> dict:
        moment = self._resolve_at(at)
        timer = self.store.get_timer()
        if timer is None:
            return {"running": False, "timer": None, "elapsed_seconds": 0,
                    "elapsed": "0:00:00"}
        started = parse_datetime(timer["started_at"])
        elapsed = max(0, int((moment - started).total_seconds()))
        return {
            "running": True,
            "timer": timer,
            "started_at": timer["started_at"],
            "elapsed_seconds": elapsed,
            "elapsed": format_duration(elapsed),
        }

    def start_timer(self, project_id, description="", at=None,
                    switch: bool = False) -> dict:
        moment = self._resolve_at(at)
        project = self.store.get_project(int(project_id))
        if project["archived"]:
            raise ValidationError(f"project {project['name']!r} is archived")
        description = validate_description(description)
        existing = self.store.get_timer()
        stopped_entry = None
        if existing is not None:
            if not switch:
                raise StateError(
                    f"timer already running for project "
                    f"{existing['project_name']!r} since {existing['started_at']}; "
                    "stop it first or use switch"
                )
            stopped_entry = self.stop_timer(at=moment)
        self.store.set_timer(project["id"], description, moment.isoformat())
        self.store.set_setting("last_timer_start_date", moment.date().isoformat())
        status = self.timer_status(at=moment)
        status["stopped_entry"] = stopped_entry
        return status

    def stop_timer(self, at=None, description=None) -> dict:
        moment = self._resolve_at(at)
        timer = self.store.get_timer()
        if timer is None:
            raise StateError("no timer is running")
        started = parse_datetime(timer["started_at"])
        raw = int((moment - started).total_seconds())
        if raw <= 0:
            raise StateError(
                "timer has not accumulated any time yet; wait or discard it"
            )
        if raw > MAX_TIMER_SECONDS:
            raise StateError(
                "timer has run over 7 days; discard it and add manual entries"
            )
        project = self.store.get_project(timer["project_id"])
        text = timer["description"] if description is None \
            else validate_description(description)
        entry = self._create_entry(
            project=project, started=started, ended=moment, raw_seconds=raw,
            description=text, billable=True, billed=False, source="timer",
        )
        self.store.clear_timer()
        return entry

    def discard_timer(self) -> dict:
        timer = self.store.get_timer()
        if timer is None:
            raise StateError("no timer is running")
        self.store.clear_timer()
        return timer

    # -- entries -----------------------------------------------------------
    def _create_entry(self, *, project, started, ended, raw_seconds,
                      description, billable, billed, source,
                      hourly_rate=None) -> dict:
        rate = project["hourly_rate"] if hourly_rate is None else parse_rate(hourly_rate)
        billed_secs = billable_seconds(raw_seconds, project["rounding_minutes"])
        amount = entry_amount(billed_secs, rate, billable)
        entry_id = self.store.add_entry(
            project_id=project["id"],
            description=description,
            started_at=started.isoformat(),
            ended_at=ended.isoformat(),
            entry_date=started.date().isoformat(),
            raw_seconds=raw_seconds,
            billable_seconds=billed_secs,
            hourly_rate=rate,
            amount=amount,
            billable=billable,
            billed=billed,
            source=source,
            created_at=self.now().isoformat(),
        )
        return self.store.get_entry(entry_id)

    def add_entry(self, project_id, *, description="", date=None,
                  start_time=None, end_time=None, duration_minutes=None,
                  started_at=None, ended_at=None, billable=True,
                  billed=False, hourly_rate=None,
                  _max_seconds=MAX_MANUAL_SECONDS) -> dict:
        """Add a manual entry.

        Give either ``started_at``/``ended_at`` datetimes, or a ``date``
        with ``duration_minutes`` (optionally ``start_time`` HH:MM,
        default 09:00), or a ``date`` with ``start_time``+``end_time``.
        """
        project = self.store.get_project(int(project_id))
        description = validate_description(description)
        if started_at is not None or ended_at is not None:
            if started_at is None or ended_at is None:
                raise ValidationError("started_at and ended_at must be given together")
            started = parse_datetime(started_at)
            ended = parse_datetime(ended_at)
        else:
            day = parse_date(date) if date is not None else self.now().date()
            start_clock = parse_clock(start_time) if start_time else time(9, 0)
            started = datetime.combine(day, start_clock).astimezone()
            if end_time is not None:
                ended = datetime.combine(day, parse_clock(end_time)).astimezone()
                if ended <= started:
                    # An end earlier than the start means past midnight.
                    ended += timedelta(days=1)
            elif duration_minutes is not None:
                try:
                    minutes = Decimal(str(duration_minutes))
                except Exception:
                    raise ValidationError("duration_minutes must be a number") from None
                if not minutes.is_finite() or minutes <= 0:
                    raise ValidationError("duration_minutes must be greater than zero")
                seconds = int((minutes * 60).to_integral_value())
                if seconds <= 0:
                    raise ValidationError("duration is too short (under one second)")
                ended = started + timedelta(seconds=seconds)
            else:
                raise ValidationError(
                    "give duration_minutes or end_time for a manual entry"
                )
        raw = int((ended - started).total_seconds())
        if raw <= 0:
            raise ValidationError("entry end must be after its start")
        if raw > _max_seconds:
            raise ValidationError("a manual entry may span at most 24 hours")
        return self._create_entry(
            project=project, started=started, ended=ended, raw_seconds=raw,
            description=description, billable=bool(billable),
            billed=bool(billed), source="manual", hourly_rate=hourly_rate,
        )

    def list_entries(self, *, client_id=None, project_id=None, month=None,
                     date_from=None, date_to=None, billed=None,
                     limit=None) -> list[dict]:
        return self.store.list_entries(
            client_id=int(client_id) if client_id is not None else None,
            project_id=int(project_id) if project_id is not None else None,
            month=validate_month(month) if month else None,
            date_from=parse_date(date_from).isoformat() if date_from else None,
            date_to=parse_date(date_to).isoformat() if date_to else None,
            billed=billed,
            limit=limit,
        )

    def delete_entry(self, entry_id) -> None:
        self.store.delete_entry(int(entry_id))

    def mark_billed(self, client_id=None, month=None) -> int:
        if client_id is not None:
            self.store.get_client(int(client_id))
        return self.store.mark_billed(
            client_id=int(client_id) if client_id is not None else None,
            month=validate_month(month) if month else None,
        )

    # -- dashboard & alerts -------------------------------------------------
    @staticmethod
    def _totals(entries: list[dict]) -> dict:
        billable_secs = sum(e["billable_seconds"] for e in entries if e["billable"])
        raw_secs = sum(e["raw_seconds"] for e in entries)
        amount = sum((e["amount"] for e in entries), Decimal("0.00"))
        return {
            "entries": len(entries),
            "raw_seconds": raw_secs,
            "billable_seconds": billable_secs,
            "hours": hours_decimal(billable_secs),
            "amount": amount,
        }

    def dashboard(self, at=None) -> dict:
        moment = self._resolve_at(at)
        today = moment.date()
        week_from = week_start_sunday(today)
        month = today.strftime("%Y-%m")
        today_entries = self.store.list_entries(
            date_from=today.isoformat(), date_to=today.isoformat()
        )
        week_entries = self.store.list_entries(
            date_from=week_from.isoformat(),
            date_to=(week_from + timedelta(days=6)).isoformat(),
        )
        month_entries = self.store.list_entries(month=month)
        unbilled = [e for e in self.store.list_entries(billed=False) if e["billable"]]
        return {
            "date": today.isoformat(),
            "week_from": week_from.isoformat(),
            "month": month,
            "today": self._totals(today_entries),
            "week": self._totals(week_entries),
            "month_totals": self._totals(month_entries),
            "unbilled": {
                "entries": len(unbilled),
                "billable_seconds": sum(e["billable_seconds"] for e in unbilled),
                "hours": hours_decimal(
                    sum(e["billable_seconds"] for e in unbilled)
                ),
                "amount": sum((e["amount"] for e in unbilled), Decimal("0.00")),
            },
            "timer": self.timer_status(at=moment),
            "alerts": self.alerts(at=moment),
        }

    def alerts(self, at=None) -> list[Alert]:
        moment = self._resolve_at(at)
        settings = self.get_settings()
        timer = self.store.get_timer()
        today = moment.date().isoformat()
        return evaluate_alerts(
            now=moment,
            running_started_at=(
                parse_datetime(timer["started_at"]) if timer else None
            ),
            timer_started_today=(
                self.store.get_setting("last_timer_start_date") == today
            ),
            entries_today=self.store.count_entries_on(today),
            long_timer_hours=settings["long_timer_hours"],
            workday_alert_time=settings["workday_alert_time"],
            workdays=settings["workdays"],
        )

    # -- demo seed ------------------------------------------------------------
    def seed_demo(self, at=None) -> dict:
        """Insert fictional demo data (idempotent).

        Clients, projects and entries are invented; entries are placed
        relative to ``at`` (default: now) so the dashboard and the
        current-month report show meaningful numbers immediately.
        """
        if self.store.get_setting("demo_seeded") == "1":
            return {"seeded": False, "clients": 0, "projects": 0, "entries": 0}
        moment = self._resolve_at(at)
        today = moment.date()

        def on(day_offset: int, hour: int, minute: int = 0) -> datetime:
            day = today + timedelta(days=day_offset)
            return datetime.combine(day, time(hour, minute)).astimezone()

        # Keep demo entries inside the current month where possible: if
        # today is early in the month, "earlier this month" offsets
        # clamp to the 1st.
        first = today.replace(day=1)
        earlier = max(first, today - timedelta(days=3))
        earlier_offset = (earlier - today).days
        prev_month_day = first - timedelta(days=10)

        clients = [
            self.add_client("Northwind Studio (demo)", "hello@northwind.example"),
            self.add_client("Levy Accounting (demo)", "office@levy.example"),
            self.add_client("Barak Law (demo)"),
        ]
        projects = [
            self.add_project(clients[0]["id"], "Brand website", "280", 6),
            self.add_project(clients[0]["id"], "Landing page fixes", "250", 15),
            self.add_project(clients[1]["id"], "Monthly bookkeeping automation", "320", 0),
            self.add_project(clients[2]["id"], "Contract review support", "450", 6),
        ]
        plan = [
            # (project, started, minutes, description, billable, billed)
            (projects[0], on(0, 9), 95, "Homepage layout revisions", True, False),
            (projects[2], on(0, 11, 15), 40, "Invoice import check", True, False),
            (projects[0], on(earlier_offset, 9), 150, "Design system components", True, False),
            (projects[1], on(earlier_offset, 14), 47, "Hero section copy tweaks", True, False),
            (projects[3], on(earlier_offset, 16), 62, "NDA clause review", True, False),
            (projects[2], on(earlier_offset, 8), 30, "Internal sync (non-billable)", False, False),
            (projects[0],
             datetime.combine(prev_month_day, time(10, 0)).astimezone(),
             180, "Previous month kickoff", True, True),
        ]
        entries = 0
        for project, started, minutes, text, billable, billed in plan:
            self.add_entry(
                project["id"], description=text,
                started_at=started, ended_at=started + timedelta(minutes=minutes),
                billable=billable, billed=billed,
            )
            entries += 1
        self.store.set_setting("demo_seeded", "1")
        return {"seeded": True, "clients": len(clients),
                "projects": len(projects), "entries": entries}
