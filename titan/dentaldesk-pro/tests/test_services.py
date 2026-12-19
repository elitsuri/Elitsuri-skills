"""Tests for dentaldesk.services.DentalService (no reports imports)."""

from datetime import date, timedelta

import pytest

from dentaldesk.errors import ConflictError, NotFoundError, ValidationError
from dentaldesk.services import DentalService
from dentaldesk.store import Store

TODAY = date(2026, 12, 19)


@pytest.fixture()
def svc(tmp_path):
    store = Store(tmp_path / "clinic.db")
    service = DentalService(store)
    yield service
    store.close()


@pytest.fixture()
def patient_id(svc):
    return svc.add_patient(
        "Dana Levi", "050-2000001", "dana@example.com", "1990-04-12"
    )


@pytest.fixture()
def dentist_id(svc):
    return svc.add_dentist("Dr. Maya Levi", "General dentistry")


# -------------------------------------------------------------- patients

def test_add_and_get_patient(svc, patient_id):
    patient = svc.get_patient(patient_id)
    assert patient["id"] == patient_id
    assert patient["name"] == "Dana Levi"
    assert patient["phone"] == "050-2000001"
    assert patient["email"] == "dana@example.com"
    assert patient["birth_date"] == "1990-04-12"
    assert patient["allergies"] == ""
    assert patient["notes"] == ""


def test_add_patient_minimal(svc):
    pid = svc.add_patient("  Minimal Person  ")
    patient = svc.get_patient(pid)
    assert patient["name"] == "Minimal Person"
    assert patient["birth_date"] is None


@pytest.mark.parametrize("name", ["", "   ", None, 42, "x" * 121])
def test_add_patient_bad_name(svc, name):
    with pytest.raises(ValidationError):
        svc.add_patient(name)


@pytest.mark.parametrize(
    "email", ["not-an-email", "a@@b.com", "a b@c.com", "@example.com"]
)
def test_add_patient_bad_email(svc, email):
    with pytest.raises(ValidationError):
        svc.add_patient("Some Person", email=email)


@pytest.mark.parametrize("phone", ["call-me", "050#123", "x" * 41])
def test_add_patient_bad_phone(svc, phone):
    with pytest.raises(ValidationError):
        svc.add_patient("Some Person", phone=phone)


@pytest.mark.parametrize(
    "birth_date", ["1990-02-30", "12/04/1990", "2999-01-01", "soon"]
)
def test_add_patient_bad_birth_date(svc, birth_date):
    with pytest.raises(ValidationError):
        svc.add_patient("Some Person", birth_date=birth_date)


def test_add_patient_duplicate_email_conflict(svc, patient_id):
    with pytest.raises(ConflictError):
        svc.add_patient("Other Person", email="DANA@example.com")


def test_add_patient_same_name_and_phone_allowed(svc, patient_id):
    # Only email is unique; namesakes sharing a family phone are fine.
    pid = svc.add_patient("Dana Levi", "050-2000001")
    assert pid != patient_id


def test_add_patients_without_email_allowed(svc):
    svc.add_patient("First Person")
    svc.add_patient("Second Person")
    assert len(svc.list_patients()) == 2


def test_get_patient_not_found(svc):
    with pytest.raises(NotFoundError):
        svc.get_patient(999)


@pytest.mark.parametrize("bad_id", [0, -1, True, "1", 1.5, None])
def test_get_patient_bad_id(svc, bad_id):
    with pytest.raises(ValidationError):
        svc.get_patient(bad_id)


def test_list_patients_sorted_and_searchable(svc):
    svc.add_patient("Zohar Ben", "050-1111111", "zohar@example.com")
    svc.add_patient("aviv Bar", "050-2222222", "aviv@example.com")
    svc.add_patient("Maya Chen", "050-3333333", "maya@example.com")
    names = [p["name"] for p in svc.list_patients()]
    assert names == ["aviv Bar", "Maya Chen", "Zohar Ben"]
    assert [p["name"] for p in svc.list_patients("MAYA")] == ["Maya Chen"]
    assert [p["name"] for p in svc.list_patients("2222")] == ["aviv Bar"]
    assert [p["name"] for p in svc.list_patients("zohar@")] == ["Zohar Ben"]
    assert svc.list_patients("nobody") == []


def test_list_patients_search_escapes_wildcards(svc):
    svc.add_patient("Percent % Person")
    svc.add_patient("Plain Person")
    results = svc.list_patients("%")
    assert [p["name"] for p in results] == ["Percent % Person"]


# -------------------------------------------------------------- dentists

def test_add_and_list_dentists(svc, dentist_id):
    other = svc.add_dentist("Dr. Noam Cohen", "Orthodontics")
    dentists = svc.list_dentists()
    assert [d["id"] for d in dentists] == [dentist_id, other]
    assert dentists[0]["active"] is True
    assert dentists[0]["specialty"] == "General dentistry"


def test_dentist_activation_cycle(svc, dentist_id):
    updated = svc.set_dentist_active(dentist_id, False)
    assert updated["active"] is False
    assert svc.list_dentists(active_only=True) == []
    assert len(svc.list_dentists()) == 1
    updated = svc.set_dentist_active(dentist_id, True)
    assert updated["active"] is True
    assert len(svc.list_dentists(active_only=True)) == 1


def test_set_dentist_active_bad_values(svc, dentist_id):
    with pytest.raises(NotFoundError):
        svc.set_dentist_active(999, True)
    with pytest.raises(ValidationError):
        svc.set_dentist_active(dentist_id, "yes")


def test_add_dentist_validation(svc):
    with pytest.raises(ValidationError):
        svc.add_dentist("")
    with pytest.raises(ValidationError):
        svc.add_dentist("Dr. X", email="bogus")


# ----------------------------------------------------------- appointments

def test_book_and_list_appointment(svc, patient_id, dentist_id):
    appt_id = svc.book_appointment(
        patient_id, dentist_id,
        "2026-12-20T09:00", "2026-12-20T09:45", "Checkup",
    )
    appointments = svc.list_appointments()
    assert len(appointments) == 1
    appt = appointments[0]
    assert appt["id"] == appt_id
    assert appt["status"] == "scheduled"
    assert appt["start_at"] == "2026-12-20T09:00:00"
    assert appt["start"] == appt["start_at"]
    assert appt["end"] == "2026-12-20T09:45:00"
    assert appt["reason"] == "Checkup"


def test_book_appointment_unknown_patient_or_dentist(
    svc, patient_id, dentist_id
):
    with pytest.raises(NotFoundError):
        svc.book_appointment(999, dentist_id,
                             "2026-12-20T09:00", "2026-12-20T10:00")
    with pytest.raises(NotFoundError):
        svc.book_appointment(patient_id, 999,
                             "2026-12-20T09:00", "2026-12-20T10:00")


@pytest.mark.parametrize(
    "start,end",
    [
        ("2026-12-20T10:00", "2026-12-20T09:00"),
        ("2026-12-20T09:00", "2026-12-20T09:00"),
        ("2026-12-20T09:00", "2026-12-20T17:00:01"),  # over 8 hours
        ("not-a-time", "2026-12-20T10:00"),
        ("2026-12-20T09:00", "2026-12-20"),
    ],
)
def test_book_appointment_bad_times(svc, patient_id, dentist_id, start, end):
    with pytest.raises(ValidationError):
        svc.book_appointment(patient_id, dentist_id, start, end)


def test_book_appointment_exactly_eight_hours_ok(svc, patient_id, dentist_id):
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-20T08:00", "2026-12-20T16:00")
    assert len(svc.list_appointments()) == 1


def test_book_appointment_dentist_conflict(svc, patient_id, dentist_id):
    other_patient = svc.add_patient("Other Person")
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-20T09:00", "2026-12-20T10:00")
    with pytest.raises(ConflictError):
        svc.book_appointment(other_patient, dentist_id,
                             "2026-12-20T09:30", "2026-12-20T10:30")


def test_book_appointment_patient_conflict(svc, patient_id, dentist_id):
    other_dentist = svc.add_dentist("Dr. Other")
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-20T09:00", "2026-12-20T10:00")
    with pytest.raises(ConflictError):
        svc.book_appointment(patient_id, other_dentist,
                             "2026-12-20T09:59", "2026-12-20T10:30")


def test_book_appointment_back_to_back_ok(svc, patient_id, dentist_id):
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-20T09:00", "2026-12-20T10:00")
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-20T10:00:00", "2026-12-20T11:00")
    assert len(svc.list_appointments()) == 2


def test_book_appointment_different_dentist_and_patient_ok(
    svc, patient_id, dentist_id
):
    other_patient = svc.add_patient("Other Person")
    other_dentist = svc.add_dentist("Dr. Other")
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-20T09:00", "2026-12-20T10:00")
    svc.book_appointment(other_patient, other_dentist,
                         "2026-12-20T09:00", "2026-12-20T10:00")
    assert len(svc.list_appointments()) == 2


def test_cancelled_appointment_frees_slot(svc, patient_id, dentist_id):
    appt_id = svc.book_appointment(patient_id, dentist_id,
                                   "2026-12-20T09:00", "2026-12-20T10:00")
    svc.set_appointment_status(appt_id, "cancelled")
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-20T09:00", "2026-12-20T10:00")
    assert len(svc.list_appointments(status="scheduled")) == 1


def test_book_with_inactive_dentist_rejected(svc, patient_id, dentist_id):
    svc.set_dentist_active(dentist_id, False)
    with pytest.raises(ConflictError):
        svc.book_appointment(patient_id, dentist_id,
                             "2026-12-20T09:00", "2026-12-20T10:00")


@pytest.mark.parametrize("status", ["completed", "cancelled", "no_show"])
def test_appointment_status_transitions(
    svc, patient_id, dentist_id, status
):
    appt_id = svc.book_appointment(patient_id, dentist_id,
                                   "2026-12-20T09:00", "2026-12-20T10:00")
    updated = svc.set_appointment_status(appt_id, status)
    assert updated["status"] == status
    # Terminal states cannot change again.
    with pytest.raises(ConflictError):
        svc.set_appointment_status(appt_id, "cancelled")
    with pytest.raises(ConflictError):
        svc.set_appointment_status(appt_id, "scheduled")


def test_appointment_status_invalid(svc, patient_id, dentist_id):
    appt_id = svc.book_appointment(patient_id, dentist_id,
                                   "2026-12-20T09:00", "2026-12-20T10:00")
    with pytest.raises(ValidationError):
        svc.set_appointment_status(appt_id, "done")
    with pytest.raises(NotFoundError):
        svc.set_appointment_status(999, "completed")


def test_list_appointments_filters(svc, patient_id, dentist_id):
    other_patient = svc.add_patient("Other Person")
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-20T09:00", "2026-12-20T10:00")
    svc.book_appointment(other_patient, dentist_id,
                         "2026-12-20T11:00", "2026-12-20T12:00")
    svc.book_appointment(patient_id, dentist_id,
                         "2026-12-21T09:00", "2026-12-21T10:00")
    assert len(svc.list_appointments(date="2026-12-20")) == 2
    assert len(svc.list_appointments(patient_id=patient_id)) == 2
    assert len(svc.list_appointments(dentist_id=dentist_id)) == 3
    assert len(svc.list_appointments(
        date="2026-12-20", patient_id=patient_id)) == 1
    assert svc.list_appointments(patient_id=999) == []
    with pytest.raises(ValidationError):
        svc.list_appointments(date="20-12-2026")
    with pytest.raises(ValidationError):
        svc.list_appointments(status="bogus")


def test_booking_conflict_across_connections(tmp_path):
    path = tmp_path / "clinic.db"
    store_one, store_two = Store(path), Store(path)
    try:
        svc_one, svc_two = DentalService(store_one), DentalService(store_two)
        pid = svc_one.add_patient("Shared Person")
        did = svc_one.add_dentist("Dr. Shared")
        svc_one.book_appointment(pid, did,
                                 "2026-12-20T09:00", "2026-12-20T10:00")
        with pytest.raises(ConflictError):
            svc_two.book_appointment(pid, did,
                                     "2026-12-20T09:30", "2026-12-20T10:30")
    finally:
        store_one.close()
        store_two.close()


# -------------------------------------------------------- treatment plans

@pytest.fixture()
def plan_id(svc, patient_id, dentist_id):
    return svc.create_treatment_plan(patient_id, dentist_id, "Restoration")


def test_create_plan_defaults_to_draft(svc, plan_id):
    plan = svc.get_plan(plan_id)
    assert plan["status"] == "draft"
    assert plan["title"] == "Restoration"
    assert plan["items"] == []
    assert plan["total_cents"] == 0
    assert plan["completed_cents"] == 0
    assert plan["remaining_cents"] == 0


def test_create_plan_unknown_refs(svc, patient_id, dentist_id):
    with pytest.raises(NotFoundError):
        svc.create_treatment_plan(999, dentist_id, "Plan")
    with pytest.raises(NotFoundError):
        svc.create_treatment_plan(patient_id, 999, "Plan")
    with pytest.raises(ValidationError):
        svc.create_treatment_plan(patient_id, dentist_id, "  ")


def test_add_plan_item(svc, plan_id):
    item_id = svc.add_plan_item(plan_id, 16, "Crown", 180000, surfaces="mod")
    plan = svc.get_plan(plan_id)
    assert plan["items"][0]["id"] == item_id
    assert plan["items"][0]["surfaces"] == "MOD"
    assert plan["items"][0]["status"] == "pending"
    assert plan["total_cents"] == 180000
    assert plan["remaining_cents"] == 180000


@pytest.mark.parametrize(
    "kwargs",
    [
        {"tooth": 19, "procedure": "Crown", "price_cents": 100},
        {"tooth": 16, "procedure": "", "price_cents": 100},
        {"tooth": 16, "procedure": "Crown", "price_cents": -1},
        {"tooth": 16, "procedure": "Crown", "price_cents": 100_000_001},
        {"tooth": 16, "procedure": "Crown", "price_cents": 10.5},
        {"tooth": 16, "procedure": "Crown", "price_cents": True},
        {"tooth": 16, "procedure": "Crown", "price_cents": 100,
         "surfaces": "MX"},
        {"tooth": 16, "procedure": "Crown", "price_cents": 100,
         "surfaces": "MM"},
    ],
)
def test_add_plan_item_validation(svc, plan_id, kwargs):
    with pytest.raises(ValidationError):
        svc.add_plan_item(plan_id, **kwargs)


def test_add_plan_item_unknown_plan(svc):
    with pytest.raises(NotFoundError):
        svc.add_plan_item(999, 16, "Crown", 100)


def test_approve_plan_requires_items(svc, plan_id):
    with pytest.raises(ConflictError):
        svc.approve_plan(plan_id)
    svc.add_plan_item(plan_id, 16, "Crown", 1000)
    plan = svc.approve_plan(plan_id)
    assert plan["status"] == "approved"
    with pytest.raises(ConflictError):
        svc.approve_plan(plan_id)


def test_approve_plan_all_items_cancelled(svc, plan_id):
    item_id = svc.add_plan_item(plan_id, 16, "Crown", 1000)
    svc.cancel_plan_item(item_id)
    with pytest.raises(ConflictError):
        svc.approve_plan(plan_id)


def test_complete_plan_item_charges_patient(svc, plan_id, patient_id):
    item_id = svc.add_plan_item(plan_id, 16, "Crown", 180000, surfaces="MOD")
    svc.approve_plan(plan_id)
    charge_id = svc.complete_plan_item(item_id, "2026-12-20")
    assert charge_id > 0
    charge = svc.get_charge(charge_id)
    assert charge["patient_id"] == patient_id
    assert charge["amount_cents"] == 180000
    assert charge["charge_date"] == "2026-12-20"
    assert "Crown" in charge["description"]
    assert "16" in charge["description"]
    plan = svc.get_plan(plan_id)
    assert plan["status"] == "completed"  # auto-completed
    assert plan["completed_cents"] == 180000
    assert plan["remaining_cents"] == 0
    assert plan["items"][0]["charge_id"] == charge_id
    assert svc.patient_balance(patient_id)["balance_cents"] == 180000


def test_complete_zero_price_item_creates_no_charge(svc, plan_id, patient_id):
    item_id = svc.add_plan_item(plan_id, 11, "Free review", 0)
    svc.approve_plan(plan_id)
    assert svc.complete_plan_item(item_id, "2026-12-20") == 0
    assert svc.patient_balance(patient_id)["charged_cents"] == 0
    assert svc.get_plan(plan_id)["status"] == "completed"


def test_plan_totals_with_mixed_items(svc, plan_id):
    done = svc.add_plan_item(plan_id, 16, "Crown", 100000)
    svc.add_plan_item(plan_id, 26, "Filling", 40000)
    dropped = svc.add_plan_item(plan_id, 36, "Implant", 300000)
    svc.cancel_plan_item(dropped)
    svc.approve_plan(plan_id)
    svc.complete_plan_item(done, "2026-12-20")
    plan = svc.get_plan(plan_id)
    assert plan["status"] == "approved"  # one item still pending
    assert plan["total_cents"] == 140000  # cancelled item excluded
    assert plan["completed_cents"] == 100000
    assert plan["remaining_cents"] == 40000


def test_plan_auto_completes_after_last_cancel(svc, plan_id):
    done = svc.add_plan_item(plan_id, 16, "Crown", 100000)
    dropped = svc.add_plan_item(plan_id, 26, "Filling", 40000)
    svc.approve_plan(plan_id)
    svc.complete_plan_item(done, "2026-12-20")
    svc.cancel_plan_item(dropped)
    assert svc.get_plan(plan_id)["status"] == "completed"


def test_complete_item_twice_conflict(svc, plan_id):
    item_id = svc.add_plan_item(plan_id, 16, "Crown", 1000)
    svc.approve_plan(plan_id)
    svc.complete_plan_item(item_id, "2026-12-20")
    with pytest.raises(ConflictError):
        svc.complete_plan_item(item_id, "2026-12-21")
    with pytest.raises(ConflictError):
        svc.cancel_plan_item(item_id)


def test_cancel_completed_item_conflict(svc, plan_id):
    item_id = svc.add_plan_item(plan_id, 16, "Crown", 1000)
    svc.add_plan_item(plan_id, 26, "Filling", 500)
    svc.approve_plan(plan_id)
    svc.cancel_plan_item(item_id)
    with pytest.raises(ConflictError):
        svc.complete_plan_item(item_id, "2026-12-20")


def test_add_item_to_completed_plan_conflict(svc, plan_id):
    item_id = svc.add_plan_item(plan_id, 16, "Crown", 1000)
    svc.approve_plan(plan_id)
    svc.complete_plan_item(item_id, "2026-12-20")
    with pytest.raises(ConflictError):
        svc.add_plan_item(plan_id, 26, "Filling", 500)


def test_plan_item_unknown_ids(svc):
    with pytest.raises(NotFoundError):
        svc.complete_plan_item(999, "2026-12-20")
    with pytest.raises(NotFoundError):
        svc.cancel_plan_item(999)
    with pytest.raises(NotFoundError):
        svc.get_plan(999)
    with pytest.raises(ValidationError):
        svc.complete_plan_item(1, "20-12-2026")


# ----------------------------------------------------------------- visits

def test_record_and_list_visits(svc, patient_id, dentist_id):
    appt_id = svc.book_appointment(patient_id, dentist_id,
                                   "2026-12-20T09:00", "2026-12-20T10:00")
    visit_id = svc.record_visit(
        patient_id, dentist_id, "2026-12-20", "Checkup done",
        diagnosis="Healthy", appointment_id=appt_id,
    )
    svc.record_visit(patient_id, dentist_id, "2026-12-10", "Earlier visit")
    visits = svc.list_visits(patient_id)
    assert [v["summary"] for v in visits] == ["Earlier visit", "Checkup done"]
    assert visits[1]["id"] == visit_id
    assert visits[1]["appointment_id"] == appt_id
    assert visits[0]["appointment_id"] is None


def test_record_visit_appointment_mismatch(svc, patient_id, dentist_id):
    other_patient = svc.add_patient("Other Person")
    other_dentist = svc.add_dentist("Dr. Other")
    appt_id = svc.book_appointment(patient_id, dentist_id,
                                   "2026-12-20T09:00", "2026-12-20T10:00")
    with pytest.raises(ValidationError):
        svc.record_visit(other_patient, dentist_id, "2026-12-20",
                         "Summary", appointment_id=appt_id)
    with pytest.raises(ValidationError):
        svc.record_visit(patient_id, other_dentist, "2026-12-20",
                         "Summary", appointment_id=appt_id)
    with pytest.raises(NotFoundError):
        svc.record_visit(patient_id, dentist_id, "2026-12-20",
                         "Summary", appointment_id=999)


def test_record_visit_validation(svc, patient_id, dentist_id):
    with pytest.raises(ValidationError):
        svc.record_visit(patient_id, dentist_id, "2026-12-20", "  ")
    with pytest.raises(ValidationError):
        svc.record_visit(patient_id, dentist_id, "bad-date", "Summary")
    with pytest.raises(NotFoundError):
        svc.record_visit(999, dentist_id, "2026-12-20", "Summary")
    with pytest.raises(NotFoundError):
        svc.list_visits(999)


# -------------------------------------------------------------- lab orders

def test_lab_order_lifecycle(svc, patient_id):
    order_id = svc.create_lab_order(
        patient_id, "BrightLab", "Crown", "2026-12-27",
        cost_cents=55000, tooth=16,
    )
    assert svc.get_lab_order(order_id)["status"] == "ordered"
    for status in ("sent", "received", "fitted"):
        assert svc.set_lab_status(order_id, status)["status"] == status
    with pytest.raises(ConflictError):
        svc.set_lab_status(order_id, "cancelled")


@pytest.mark.parametrize(
    "path,bad_next",
    [
        ([], "received"),          # cannot skip sent
        ([], "fitted"),
        ([], "ordered"),           # no-op
        (["sent"], "fitted"),      # cannot skip received
        (["sent"], "ordered"),     # cannot go backwards
        (["cancelled"], "sent"),
        (["cancelled"], "cancelled"),
    ],
)
def test_lab_order_illegal_transitions(svc, patient_id, path, bad_next):
    order_id = svc.create_lab_order(patient_id, "Lab", "Crown", "2026-12-27")
    for status in path:
        svc.set_lab_status(order_id, status)
    with pytest.raises(ConflictError):
        svc.set_lab_status(order_id, bad_next)


@pytest.mark.parametrize("path", [[], ["sent"], ["sent", "received"]])
def test_lab_order_cancel_from_any_in_flight_state(svc, patient_id, path):
    order_id = svc.create_lab_order(patient_id, "Lab", "Crown", "2026-12-27")
    for status in path:
        svc.set_lab_status(order_id, status)
    assert svc.set_lab_status(order_id, "cancelled")["status"] == "cancelled"


def test_lab_order_validation(svc, patient_id):
    with pytest.raises(NotFoundError):
        svc.create_lab_order(999, "Lab", "Crown", "2026-12-27")
    with pytest.raises(ValidationError):
        svc.create_lab_order(patient_id, "", "Crown", "2026-12-27")
    with pytest.raises(ValidationError):
        svc.create_lab_order(patient_id, "Lab", "Crown", "27-12-2026")
    with pytest.raises(ValidationError):
        svc.create_lab_order(patient_id, "Lab", "Crown", "2026-12-27",
                             cost_cents=-1)
    with pytest.raises(ValidationError):
        svc.create_lab_order(patient_id, "Lab", "Crown", "2026-12-27",
                             tooth=99)
    order_id = svc.create_lab_order(patient_id, "Lab", "Crown", "2026-12-27")
    with pytest.raises(ValidationError):
        svc.set_lab_status(order_id, "shipped")
    with pytest.raises(NotFoundError):
        svc.set_lab_status(999, "sent")


def test_list_lab_orders_filter(svc, patient_id):
    first = svc.create_lab_order(patient_id, "Lab A", "Crown", "2026-12-27")
    svc.create_lab_order(patient_id, "Lab B", "Bridge", "2026-12-25")
    svc.set_lab_status(first, "sent")
    assert len(svc.list_lab_orders()) == 2
    assert [o["id"] for o in svc.list_lab_orders(status="sent")] == [first]
    # Ordered by due date.
    assert svc.list_lab_orders()[0]["lab_name"] == "Lab B"
    with pytest.raises(ValidationError):
        svc.list_lab_orders(status="bogus")


# ---------------------------------------------------------------- supplies

def test_add_supply_and_movements(svc):
    supply_id = svc.add_supply("Gloves", "box", quantity=10,
                               reorder_level=3, unit_cost_cents=3200)
    supply = svc.get_supply(supply_id)
    assert supply["quantity"] == 10
    movements = svc.list_supply_movements(supply_id)
    assert [(m["delta"], m["reason"]) for m in movements] == [
        (10, "initial stock")
    ]


def test_add_supply_zero_quantity_no_movement(svc):
    supply_id = svc.add_supply("Empty Item")
    assert svc.list_supply_movements(supply_id) == []
    assert svc.get_supply(supply_id)["unit"] == "pcs"


def test_add_supply_duplicate_name_conflict(svc):
    svc.add_supply("Nitrile Gloves")
    with pytest.raises(ConflictError):
        svc.add_supply("nitrile gloves")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": ""},
        {"name": "X", "unit": ""},
        {"name": "X", "quantity": -1},
        {"name": "X", "quantity": 1.5},
        {"name": "X", "reorder_level": -1},
        {"name": "X", "unit_cost_cents": -100},
        {"name": "X", "unit_cost_cents": 100_000_001},
    ],
)
def test_add_supply_validation(svc, kwargs):
    with pytest.raises(ValidationError):
        svc.add_supply(**kwargs)


def test_adjust_supply(svc):
    supply_id = svc.add_supply("Resin", quantity=10)
    assert svc.adjust_supply(supply_id, -4, "Used in treatment") == 6
    assert svc.adjust_supply(supply_id, 20, "Delivery") == 26
    deltas = [m["delta"] for m in svc.list_supply_movements(supply_id)]
    assert deltas == [10, -4, 20]
    assert svc.get_supply(supply_id)["quantity"] == 26


def test_adjust_supply_never_negative(svc):
    supply_id = svc.add_supply("Resin", quantity=3)
    with pytest.raises(ConflictError):
        svc.adjust_supply(supply_id, -4, "Used")
    # Failed adjustment leaves stock and ledger untouched.
    assert svc.get_supply(supply_id)["quantity"] == 3
    assert len(svc.list_supply_movements(supply_id)) == 1
    assert svc.adjust_supply(supply_id, -3, "Used") == 0


@pytest.mark.parametrize("delta", [0, 1.5, True, "5", None])
def test_adjust_supply_bad_delta(svc, delta):
    supply_id = svc.add_supply("Resin", quantity=3)
    with pytest.raises(ValidationError):
        svc.adjust_supply(supply_id, delta, "Correction")


def test_adjust_supply_unknown(svc):
    with pytest.raises(NotFoundError):
        svc.adjust_supply(999, 1, "Delivery")


def test_list_supplies_low_only(svc):
    svc.add_supply("Plenty", quantity=50, reorder_level=5)
    svc.add_supply("At Level", quantity=5, reorder_level=5)
    svc.add_supply("Below Level", quantity=1, reorder_level=5)
    svc.add_supply("Empty No Reorder", quantity=0, reorder_level=0)
    low_names = {s["name"] for s in svc.list_supplies(low_only=True)}
    assert low_names == {"At Level", "Below Level", "Empty No Reorder"}
    assert len(svc.list_supplies()) == 4


# ------------------------------------------------------- charges/payments

def test_charge_payment_and_balance(svc, patient_id):
    svc.add_charge(patient_id, "Cleaning", 30000, "2026-12-01")
    svc.add_charge(patient_id, "Filling", 45000, "2026-12-02")
    svc.record_payment(patient_id, 50000, "2026-12-03")
    balance = svc.patient_balance(patient_id)
    assert balance == {
        "patient_id": patient_id,
        "charged_cents": 75000,
        "paid_cents": 50000,
        "balance_cents": 25000,
    }


def test_balance_empty_patient(svc, patient_id):
    balance = svc.patient_balance(patient_id)
    assert balance["charged_cents"] == 0
    assert balance["paid_cents"] == 0
    assert balance["balance_cents"] == 0
    with pytest.raises(NotFoundError):
        svc.patient_balance(999)


def test_overpayment_becomes_credit(svc, patient_id):
    svc.add_charge(patient_id, "Consultation", 15000, "2026-12-01")
    svc.record_payment(patient_id, 20000, "2026-12-01", method="cash")
    assert svc.patient_balance(patient_id)["balance_cents"] == -5000


@pytest.mark.parametrize("amount", [0, -100, 100_000_001, 10.5, True])
def test_charge_and_payment_amount_validation(svc, patient_id, amount):
    with pytest.raises(ValidationError):
        svc.add_charge(patient_id, "Thing", amount, "2026-12-01")
    with pytest.raises(ValidationError):
        svc.record_payment(patient_id, amount, "2026-12-01")


def test_charge_validation(svc, patient_id, dentist_id):
    with pytest.raises(NotFoundError):
        svc.add_charge(999, "Thing", 1000, "2026-12-01")
    with pytest.raises(ValidationError):
        svc.add_charge(patient_id, "  ", 1000, "2026-12-01")
    with pytest.raises(ValidationError):
        svc.add_charge(patient_id, "Thing", 1000, "01-12-2026")
    other = svc.add_patient("Other Person")
    visit_id = svc.record_visit(other, dentist_id, "2026-12-01", "Visit")
    with pytest.raises(ValidationError):
        svc.add_charge(patient_id, "Thing", 1000, "2026-12-01",
                       visit_id=visit_id)
    with pytest.raises(NotFoundError):
        svc.add_charge(patient_id, "Thing", 1000, "2026-12-01",
                       visit_id=999)
    own_visit = svc.record_visit(patient_id, dentist_id,
                                 "2026-12-01", "Visit")
    charge_id = svc.add_charge(patient_id, "Thing", 1000, "2026-12-01",
                               visit_id=own_visit)
    assert svc.get_charge(charge_id)["visit_id"] == own_visit


def test_payment_validation(svc, patient_id):
    with pytest.raises(NotFoundError):
        svc.record_payment(999, 1000, "2026-12-01")
    with pytest.raises(ValidationError):
        svc.record_payment(patient_id, 1000, "bad")
    with pytest.raises(ValidationError):
        svc.record_payment(patient_id, 1000, "2026-12-01", method="  ")
    payment_id = svc.record_payment(patient_id, 1000, "2026-12-01",
                                    method="CARD")
    payments = svc.list_payments(patient_id)
    assert payments[0]["id"] == payment_id
    assert payments[0]["method"] == "card"


def test_void_charge(svc, patient_id):
    charge_id = svc.add_charge(patient_id, "Mistake", 10000, "2026-12-01")
    svc.add_charge(patient_id, "Real", 20000, "2026-12-01")
    voided = svc.void_charge(charge_id, "Charged in error")
    assert voided["voided"] is True
    assert voided["void_reason"] == "Charged in error"
    assert svc.patient_balance(patient_id)["charged_cents"] == 20000
    with pytest.raises(ConflictError):
        svc.void_charge(charge_id, "Again")
    with pytest.raises(NotFoundError):
        svc.void_charge(999, "No such charge")


def test_void_charge_blocked_when_paid(svc, patient_id):
    charge_id = svc.add_charge(patient_id, "Cleaning", 10000, "2026-12-01")
    svc.record_payment(patient_id, 10000, "2026-12-01")
    with pytest.raises(ConflictError):
        svc.void_charge(charge_id, "Duplicate")
    assert svc.get_charge(charge_id)["voided"] is False


def test_void_charge_partially_covered_by_other_balance(svc, patient_id):
    first = svc.add_charge(patient_id, "First", 10000, "2026-12-01")
    svc.add_charge(patient_id, "Second", 10000, "2026-12-01")
    svc.record_payment(patient_id, 5000, "2026-12-02")
    # Balance 15000; voiding 10000 leaves 5000 owed: allowed.
    svc.void_charge(first, "Duplicate")
    assert svc.patient_balance(patient_id)["balance_cents"] == 5000


def test_list_charges_and_payments(svc, patient_id):
    svc.add_charge(patient_id, "Later", 2000, "2026-12-05")
    svc.add_charge(patient_id, "Earlier", 1000, "2026-12-01")
    assert [c["description"] for c in svc.list_charges(patient_id)] == [
        "Earlier", "Later",
    ]
    svc.record_payment(patient_id, 500, "2026-12-02")
    assert len(svc.list_payments()) == 1
    assert svc.list_charges(999) == []


# ----------------------------------------------------------------- recalls

def test_recall_lifecycle(svc, patient_id):
    recall_id = svc.set_recall(patient_id, "Checkup", "2027-06-01")
    assert [r["id"] for r in svc.list_recalls()] == [recall_id]
    assert svc.list_recalls()[0]["recall_type"] == "checkup"
    completed = svc.complete_recall(recall_id, "2027-06-02")
    assert completed["status"] == "done"
    assert completed["completed_date"] == "2027-06-02"
    # Completion schedules the next checkup 12 months out.
    pending = svc.list_recalls()
    assert [r["id"] for r in pending] == [completed["next_recall_id"]]
    assert pending[0]["due_date"] == "2028-06-02"
    assert len(svc.list_recalls(include_done=True)) == 2
    with pytest.raises(ConflictError):
        svc.complete_recall(recall_id, "2027-06-03")


def test_list_recalls_due_before_inclusive(svc, patient_id):
    other = svc.add_patient("Other Person")
    svc.set_recall(patient_id, "checkup", "2026-12-01")
    svc.set_recall(patient_id, "hygiene", "2026-12-19")
    svc.set_recall(other, "checkup", "2027-01-15")
    due = svc.list_recalls(due_before="2026-12-19")
    assert [r["recall_type"] for r in due] == ["checkup", "hygiene"]
    assert len(svc.list_recalls()) == 3
    with pytest.raises(ValidationError):
        svc.list_recalls(due_before="19-12-2026")


def test_recall_validation(svc, patient_id):
    with pytest.raises(NotFoundError):
        svc.set_recall(999, "Checkup", "2027-06-01")
    with pytest.raises(ValidationError):
        svc.set_recall(patient_id, "", "2027-06-01")
    with pytest.raises(ValidationError):
        svc.set_recall(patient_id, "Checkup", "bad")
    with pytest.raises(NotFoundError):
        svc.complete_recall(999, "2027-06-01")
    recall_id = svc.set_recall(patient_id, "Checkup", "2027-06-01")
    with pytest.raises(ValidationError):
        svc.complete_recall(recall_id, "bad")


# --------------------------------------------------------------- seed demo

def test_seed_demo_counts(svc):
    counts = svc.seed_demo(today=TODAY)
    assert counts["dentists"] == 3
    assert counts["patients"] == 6
    assert counts["appointments"] == 6
    assert counts["treatment_plans"] == 2
    assert counts["plan_items"] == 5
    assert counts["visits"] == 2
    assert counts["lab_orders"] == 2
    assert counts["supplies"] == 5
    assert counts["charges"] == 4  # includes completed plan item charge
    assert counts["payments"] == 3
    assert counts["recalls"] == 4


def test_seed_demo_content(svc):
    svc.seed_demo(today=TODAY)
    # Low stock exists.
    assert svc.list_supplies(low_only=True)
    # One patient in arrears, one in credit, one settled.
    balances = [
        svc.patient_balance(p["id"])["balance_cents"]
        for p in svc.list_patients()
    ]
    assert max(balances) > 0
    assert min(balances) < 0
    assert 0 in balances
    # Overdue and upcoming recalls; completed one hidden by default.
    overdue = svc.list_recalls(due_before=(TODAY - timedelta(days=1))
                               .isoformat())
    assert overdue
    assert len(svc.list_recalls(include_done=True)) == 4
    # Lab order in flight and appointment states present.
    assert svc.list_lab_orders(status="sent")
    statuses = {a["status"] for a in svc.list_appointments()}
    assert {"scheduled", "completed", "no_show"} <= statuses
    # Approved plan with a completed, charged item.
    plans = svc.list_plans(status="approved")
    assert len(plans) == 1
    plan = svc.get_plan(plans[0]["id"])
    assert plan["completed_cents"] == 25000
    assert plan["remaining_cents"] == 225000


def test_seed_demo_refuses_non_empty_practice(svc, patient_id):
    with pytest.raises(ConflictError):
        svc.seed_demo(today=TODAY)


def test_seed_demo_second_call_conflicts(svc):
    svc.seed_demo(today=TODAY)
    with pytest.raises(ConflictError):
        svc.seed_demo(today=TODAY)
    assert len(svc.list_patients()) == 6


def test_seed_demo_accepts_string_and_default_today(svc):
    counts = svc.seed_demo(today="2026-12-19")
    assert counts["patients"] == 6


def test_seed_demo_default_today(svc):
    counts = svc.seed_demo()
    assert counts["patients"] == 6
    with pytest.raises(ValidationError):
        DentalService(Store(":memory:")).seed_demo(today="not-a-date")
