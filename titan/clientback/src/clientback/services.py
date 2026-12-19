"""Application services: the daily win-back workflow on top of the store."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from . import domain
from .domain import (BirthdayInfo, Client, MessageLog, Rhythm, Visit)
from .errors import ConflictError, ValidationError
from .store import Store


@dataclass(frozen=True)
class DueEntry:
    client: Client
    rhythm: Rhythm
    message: str
    last_treatment: str


@dataclass(frozen=True)
class BirthdayEntry:
    client: Client
    info: BirthdayInfo
    message: str
    already_messaged: bool


@dataclass(frozen=True)
class LoyalEntry:
    client: Client
    visit_count: int
    total_cents: int
    last_day: Optional[date]


@dataclass(frozen=True)
class TreatmentRevenue:
    treatment: str
    visit_count: int
    total_cents: int

    @property
    def average_cents(self) -> int:
        return round(self.total_cents / self.visit_count) if self.visit_count else 0


class ClientBackService:
    def __init__(self, store: Store):
        self.store = store

    # ------------------------------------------------------------- clients
    def add_client(self, name: str, phone: str = "",
                   birthday: Optional[date] = None,
                   today: Optional[date] = None) -> Client:
        return self.store.add_client(
            domain.validate_name(name), domain.validate_phone(phone),
            domain.validate_birthday(birthday, today))

    def add_visit(self, client_id: int, day: date, treatment: str,
                  amount_cents: int, today: Optional[date] = None) -> Visit:
        if amount_cents < 0:
            raise ValidationError("amount must not be negative")
        return self.store.add_visit(
            client_id, domain.validate_visit_day(day, today),
            domain.validate_treatment(treatment), amount_cents)

    def client_rhythm(self, client_id: int, today: date) -> Rhythm:
        self.store.get_client(client_id)
        return domain.rhythm(client_id, self.store.list_visits(client_id), today)

    # ------------------------------------------------------------- due list
    def due_list(self, today: date,
                 grace_days: int = domain.DEFAULT_GRACE_DAYS,
                 cooldown_days: int = domain.DEFAULT_COOLDOWN_DAYS,
                 include_messaged: bool = False) -> list[DueEntry]:
        """Clients overdue against their own rhythm, most overdue first.

        Clients already messaged within the cooldown are hidden so nobody
        gets invited twice by accident.
        """
        visits = self.store.visits_by_client()
        messages = self.store.messages_by_client()
        out: list[DueEntry] = []
        for client in self.store.list_clients():
            client_visits = visits.get(client.id, [])
            r = domain.rhythm(client.id, client_visits, today, grace_days)
            if not domain.is_due(r, grace_days):
                continue
            if not include_messaged and domain.recently_messaged(
                    messages.get(client.id, []), "winback", today, cooldown_days):
                continue
            last = domain.last_visit(client_visits)
            out.append(DueEntry(client, r,
                                domain.winback_message(client, client_visits),
                                last.treatment if last else ""))
        out.sort(key=lambda e: (-e.rhythm.overdue_ratio, -e.rhythm.overdue_days,
                                e.client.name))
        return out

    def birthdays(self, today: date, days: int = 7) -> list[BirthdayEntry]:
        messages = self.store.messages_by_client()
        out = []
        for client, info in domain.birthdays_within(
                self.store.list_clients(), today, days):
            # A birthday greeting counts as sent if one was marked within
            # the last 60 days (covers greeting a little early).
            sent = domain.recently_messaged(
                messages.get(client.id, []), "birthday", today, 60)
            out.append(BirthdayEntry(client, info,
                                     domain.birthday_message(client), sent))
        return out

    # ------------------------------------------------------------- messages
    def message_text(self, client_id: int, kind: str) -> str:
        client = self.store.get_client(client_id)
        return domain.message_for(kind, client, self.store.list_visits(client_id))

    def mark_sent(self, client_id: int, kind: str, today: date,
                  text: str = "",
                  cooldown_days: int = domain.DEFAULT_COOLDOWN_DAYS,
                  force: bool = False) -> MessageLog:
        """Record that the owner sent the message (ClientBack never sends).

        Refuses a duplicate inside the cooldown unless ``force`` is set.
        """
        kind = domain.validate_kind(kind)
        client = self.store.get_client(client_id)
        if today > date.today() + timedelta(days=1):
            raise ValidationError("sent date must not be in the future")
        existing = self.store.list_messages(client_id)
        if not force and domain.recently_messaged(existing, kind, today, cooldown_days):
            raise ConflictError(
                f"a {kind} message for client {client_id} was already marked "
                f"sent within the last {cooldown_days} days (use --force to override)")
        if not text:
            text = domain.message_for(kind, client, self.store.list_visits(client_id))
        return self.store.add_message(client_id, kind, today, text)

    # ------------------------------------------------------------- stats
    def return_stats(self, window_days: int = domain.DEFAULT_RETURN_WINDOW_DAYS,
                     kind: Optional[str] = None) -> domain.ReturnStats:
        messages = self.store.list_messages()
        if kind:
            messages = [m for m in messages if m.kind == domain.validate_kind(kind)]
        return domain.return_stats(messages, self.store.list_visits(), window_days)

    def most_loyal(self, limit: int = 10) -> list[LoyalEntry]:
        visits = self.store.visits_by_client()
        out = []
        for client in self.store.list_clients():
            cv = visits.get(client.id, [])
            if not cv:
                continue
            out.append(LoyalEntry(client, len(cv),
                                  sum(v.amount_cents for v in cv),
                                  max(v.day for v in cv)))
        out.sort(key=lambda e: (-e.visit_count, -e.total_cents, e.client.name))
        return out[:max(0, limit)]

    def revenue_by_treatment(self, year: int, month: int) -> list[TreatmentRevenue]:
        totals: dict[str, list[int]] = {}
        for v in self.store.list_visits():
            if v.day.year == year and v.day.month == month:
                bucket = totals.setdefault(v.treatment, [0, 0])
                bucket[0] += 1
                bucket[1] += v.amount_cents
        out = [TreatmentRevenue(t, c, total) for t, (c, total) in totals.items()]
        out.sort(key=lambda e: (-e.total_cents, e.treatment))
        return out

    def dashboard(self, today: date) -> dict:
        due = self.due_list(today)
        bdays = self.birthdays(today, 7)
        stats = self.return_stats()
        visits = self.store.list_visits()
        month_visits = [v for v in visits
                        if v.day.year == today.year and v.day.month == today.month]
        return {
            "today": today.isoformat(),
            "clients": self.store.count_clients(),
            "visits": len(visits),
            "due_today": len(due),
            "birthdays_this_week": len(bdays),
            "messages_sent": self.store.count_messages(),
            "clients_returned": stats.clients_returned,
            "return_rate": round(stats.return_rate, 4),
            "revenue_this_month_cents": sum(v.amount_cents for v in month_visits),
            "visits_this_month": len(month_visits),
        }

    def report(self, today: date) -> dict:
        return {
            "dashboard": self.dashboard(today),
            "due": [
                {"client_id": e.client.id, "name": e.client.name,
                 "phone": e.client.phone,
                 "interval_days": e.rhythm.interval_days,
                 "last_visit": e.rhythm.last_day.isoformat() if e.rhythm.last_day else None,
                 "expected": e.rhythm.expected_day.isoformat() if e.rhythm.expected_day else None,
                 "overdue_days": e.rhythm.overdue_days,
                 "status": e.rhythm.status, "message": e.message}
                for e in self.due_list(today)],
            "birthdays": [
                {"client_id": e.client.id, "name": e.client.name,
                 "day": e.info.day.isoformat(), "days_until": e.info.days_until,
                 "turning_age": e.info.turning_age,
                 "already_messaged": e.already_messaged, "message": e.message}
                for e in self.birthdays(today, 7)],
            "most_loyal": [
                {"client_id": e.client.id, "name": e.client.name,
                 "visits": e.visit_count, "total_cents": e.total_cents,
                 "last_visit": e.last_day.isoformat() if e.last_day else None}
                for e in self.most_loyal(10)],
            "revenue_by_treatment_this_month": [
                {"treatment": e.treatment, "visits": e.visit_count,
                 "total_cents": e.total_cents, "average_cents": e.average_cents}
                for e in self.revenue_by_treatment(today.year, today.month)],
            "return_stats": {
                "messages_sent": self.return_stats().messages_sent,
                "clients_messaged": self.return_stats().clients_messaged,
                "clients_returned": self.return_stats().clients_returned,
                "return_rate": round(self.return_stats().return_rate, 4),
            },
        }

    # ------------------------------------------------------------- demo seed
    def seed_demo(self, today: Optional[date] = None) -> dict:
        """Insert clearly fictional demo data relative to ``today``.

        Refuses to run on a non-empty database so real data is never mixed
        with demo rows.
        """
        today = today or date.today()
        if not self.store.is_empty():
            raise ConflictError("seed-demo refuses to run: database already has clients")

        def bday(days_ahead: int, year: int) -> date:
            target = today + timedelta(days=days_ahead)
            try:
                return date(year, target.month, target.day)
            except ValueError:  # 29 Feb
                return date(year, 2, 28)

        # (name, phone, birthday, [(days_ago, treatment, amount_cents), ...])
        demo = [
            ("דנה דוגמה", "050-0000001", bday(3, 1992),
             [(70, "לק ג'ל", 18000), (49, "לק ג'ל", 18000), (28, "לק ג'ל", 19000)]),
            ("נועה לדוגמה", "050-0000002", bday(40, 1988),
             [(150, "צבע ושורשים", 42000), (105, "צבע ושורשים", 42000),
              (60, "גוונים", 55000)]),
            ("מאיה טסט", "050-0000003", bday(5, 1995),
             [(35, "תספורת", 15000), (14, "תספורת", 15000)]),
            ("שירה דמו", "050-0000004", bday(90, 1990),
             [(120, "טיפול פנים", 30000), (90, "טיפול פנים", 30000),
              (60, "טיפול פנים", 32000), (30, "טיפול פנים", 32000)]),
            ("הילה פייק", "050-0000005", None,
             [(200, "החלקה", 80000), (110, "החלקה", 85000)]),
            ("רוני דוגמה", "050-0000006", bday(1, 1999),
             [(10, "מניקור", 12000), (3, "מניקור", 12000)]),
            ("תמר לדוגמה", "050-0000007", bday(200, 1985),
             [(90, "פדיקור", 16000), (62, "פדיקור", 16000), (34, "פדיקור", 17000)]),
            ("ליאור טסט", "050-0000008", None, [(5, "תספורת", 14000)]),
        ]
        clients = visits = 0
        ids = {}
        for name, phone, birthday, rows in demo:
            client = self.store.add_client(name, phone, birthday)
            ids[name] = client.id
            clients += 1
            for days_ago, treatment, cents in rows:
                self.store.add_visit(client.id, today - timedelta(days=days_ago),
                                     treatment, cents)
                visits += 1
        # One past win-back that worked: message 40 days ago, visit after it.
        shira = ids["שירה דמו"]
        self.store.add_message(shira, "winback", today - timedelta(days=40),
                               domain.winback_message(
                                   self.store.get_client(shira),
                                   self.store.list_visits(shira)))
        return {"clients": clients, "visits": visits, "messages": 1}
