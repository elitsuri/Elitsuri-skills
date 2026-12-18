import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from lead_tracker import due_leads, next_due


def lead(track="business", sent=0, last="2026-12-18T10:00:00+02:00", **kw):
    base = {
        "id": "demo",
        "track": track,
        "account": "@demo",
        "first_message_at": last,
        "last_message_at": last,
        "followups_sent": sent,
        "replied": False,
        "stopped": False,
        "events": [],
    }
    base.update(kw)
    return base


def test_business_first_followup_due_after_48h():
    when = next_due(lead())
    assert when == datetime.fromisoformat("2026-12-20T10:00:00+02:00")
    assert (when - datetime.fromisoformat("2026-12-18T10:00:00+02:00")).total_seconds() == 48 * 3600


def test_business_gaps_then_hard_stop():
    assert next_due(lead(sent=1)) is not None
    assert next_due(lead(sent=2)) is not None
    assert next_due(lead(sent=3)) is None


def test_student_single_followup():
    assert next_due(lead(track="student")) is not None
    assert next_due(lead(track="student", sent=1)) is None


def test_refusal_and_reply_stop_followups():
    assert next_due(lead(stopped=True)) is None
    assert next_due(lead(replied=True)) is None


def test_due_leads_filters_by_time():
    ledger = {"leads": [lead()]}
    early = datetime.fromisoformat("2026-12-19T10:00:00+02:00")
    late = datetime.fromisoformat("2026-12-21T10:00:00+02:00")
    assert due_leads(ledger, early) == []
    assert len(due_leads(ledger, late)) == 1
