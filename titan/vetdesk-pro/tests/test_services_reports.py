"""Tests for vetdesk.services and vetdesk.reports.

All data is fictional. Money expectations are hand-checked in cents.
"""

import os
import sys

import pytest

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"
    ),
)

from vetdesk import domain, reports, services  # noqa: E402
from vetdesk.errors import ConflictError, NotFoundError, ValidationError  # noqa: E402
from vetdesk.store import Store  # noqa: E402

TODAY = "2026-06-15"


@pytest.fixture()
def store():
    with Store(":memory:") as s:
        yield s


@pytest.fixture()
def clinic(store):
    """One owner, one pet, one vet, one nurse."""
    owner = services.add_owner(store, "Test Owner", phone="000-1")
    pet = services.add_pet(store, owner["id"], "Test Pet", "dog",
                           birth_date="2022-06-15", weight_kg=10.0)
    vet = services.add_staff(store, "Test Vet", "vet")
    nurse = services.add_staff(store, "Test Nurse", "nurse")
    return {"owner": owner, "pet": pet, "vet": vet, "nurse": nurse}


def book(store, clinic, start="2026-06-15T09:00", end="2026-06-15T09:30",
         pet=None, vet=None):
    return services.book_appointment(
        store,
        (pet or clinic["pet"])["id"],
        (vet or clinic["vet"])["id"],
        start, end,
    )


# ---------------------------------------------------------------------------
# Owners
# ---------------------------------------------------------------------------

def test_add_owner_defaults(store):
    owner = services.add_owner(store, "  Alpha Owner  ")
    assert owner["name"] == "Alpha Owner"
    assert owner["archived"] == 0
    assert owner["phone"] == ""


@pytest.mark.parametrize("bad", ["", "   ", None, 42])
def test_add_owner_requires_name(store, bad):
    with pytest.raises(ValidationError):
        services.add_owner(store, bad)


def test_update_owner_whitelist(store, clinic):
    updated = services.update_owner(
        store, clinic["owner"]["id"], phone="000-9", notes="Prefers mornings"
    )
    assert updated["phone"] == "000-9"
    assert updated["notes"] == "Prefers mornings"


def test_update_owner_rejects_unknown_field(store, clinic):
    with pytest.raises(ValidationError):
        services.update_owner(store, clinic["owner"]["id"], password="x")


def test_update_owner_not_found(store):
    with pytest.raises(NotFoundError):
        services.update_owner(store, 999, phone="1")


def test_archive_owner_keeps_pets(store, clinic):
    archived = services.archive_owner(store, clinic["owner"]["id"])
    assert archived["archived"] == 1
    pet = store.get("pets", clinic["pet"]["id"])
    assert pet["status"] == "active"
    assert store.list_owners() == []
    assert len(store.list_owners(include_archived=True)) == 1


def test_archive_owner_idempotent(store, clinic):
    services.archive_owner(store, clinic["owner"]["id"])
    again = services.archive_owner(store, clinic["owner"]["id"])
    assert again["archived"] == 1


# ---------------------------------------------------------------------------
# Pets
# ---------------------------------------------------------------------------

def test_add_pet_defaults(store, clinic):
    pet = services.add_pet(store, clinic["owner"]["id"], "Second Pet", "cat")
    assert pet["status"] == "active"
    assert pet["sex"] == "unknown"
    assert pet["birth_date"] is None


def test_add_pet_owner_must_exist(store):
    with pytest.raises(NotFoundError):
        services.add_pet(store, 999, "Pet", "dog")


def test_add_pet_archived_owner_conflict(store, clinic):
    services.archive_owner(store, clinic["owner"]["id"])
    with pytest.raises(ConflictError):
        services.add_pet(store, clinic["owner"]["id"], "Pet", "dog")


@pytest.mark.parametrize("field,value", [
    ("species", "dragon"), ("sex", "other"), ("weight_kg", -1),
    ("weight_kg", "heavy"), ("birth_date", "2026-02-30"),
])
def test_add_pet_validation(store, clinic, field, value):
    kwargs = {"species": "dog", field: value}
    with pytest.raises(ValidationError):
        services.add_pet(store, clinic["owner"]["id"], "Pet", **kwargs)


def test_microchip_unique(store, clinic):
    services.add_pet(store, clinic["owner"]["id"], "Chipped", "dog",
                     microchip="CHIP-1")
    with pytest.raises(ConflictError):
        services.add_pet(store, clinic["owner"]["id"], "Copy", "cat",
                         microchip="CHIP-1")


def test_microchip_empty_not_unique(store, clinic):
    services.add_pet(store, clinic["owner"]["id"], "One", "dog", microchip="")
    services.add_pet(store, clinic["owner"]["id"], "Two", "dog", microchip="")
    assert len(store.list_pets()) == 3


def test_microchip_reusable_after_archive(store, clinic):
    first = services.add_pet(store, clinic["owner"]["id"], "First", "dog",
                             microchip="CHIP-9")
    services.set_pet_status(store, first["id"], "archived")
    second = services.add_pet(store, clinic["owner"]["id"], "Second", "dog",
                              microchip="CHIP-9")
    assert second["microchip"] == "CHIP-9"
    # Reactivating the first would now duplicate the chip.
    with pytest.raises(ConflictError):
        services.set_pet_status(store, first["id"], "active")


def test_update_pet_and_status(store, clinic):
    updated = services.update_pet(store, clinic["pet"]["id"],
                                  breed="Example", weight_kg=11.5)
    assert updated["breed"] == "Example"
    assert updated["weight_kg"] == 11.5
    deceased = services.set_pet_status(store, clinic["pet"]["id"], "deceased")
    assert deceased["status"] == "deceased"


def test_update_pet_rejects_unknown_and_bad_status(store, clinic):
    with pytest.raises(ValidationError):
        services.update_pet(store, clinic["pet"]["id"], owner_name="x")
    with pytest.raises(ValidationError):
        services.set_pet_status(store, clinic["pet"]["id"], "missing")


def test_update_pet_microchip_conflict(store, clinic):
    services.add_pet(store, clinic["owner"]["id"], "Chipped", "dog",
                     microchip="CHIP-2")
    with pytest.raises(ConflictError):
        services.update_pet(store, clinic["pet"]["id"], microchip="CHIP-2")


# ---------------------------------------------------------------------------
# Staff
# ---------------------------------------------------------------------------

def test_add_staff_and_deactivate(store):
    member = services.add_staff(store, "Reception", "receptionist")
    assert member["active"] == 1
    inactive = services.set_staff_active(store, member["id"], False)
    assert inactive["active"] == 0
    assert store.list_staff(active_only=True) == []


def test_add_staff_bad_role(store):
    with pytest.raises(ValidationError):
        services.add_staff(store, "Boss", "manager")


def test_set_staff_active_not_found(store):
    with pytest.raises(NotFoundError):
        services.set_staff_active(store, 999, True)


# ---------------------------------------------------------------------------
# Appointments
# ---------------------------------------------------------------------------

def test_book_appointment(store, clinic):
    appointment = book(store, clinic)
    assert appointment["status"] == "scheduled"
    assert appointment["starts_at"] == "2026-06-15T09:00"


def test_book_conflict_same_vet(store, clinic):
    book(store, clinic)
    with pytest.raises(ConflictError):
        book(store, clinic, "2026-06-15T09:15", "2026-06-15T09:45")


@pytest.mark.parametrize("start,end", [
    ("2026-06-15T09:30", "2026-06-15T10:00"),  # starts when first ends
    ("2026-06-15T08:30", "2026-06-15T09:00"),  # ends when first starts
])
def test_book_touching_endpoints_ok(store, clinic, start, end):
    book(store, clinic)
    assert book(store, clinic, start, end)["status"] == "scheduled"


def test_book_same_time_different_vet_ok(store, clinic):
    book(store, clinic)
    other = book(store, clinic, vet=clinic["nurse"])
    assert other["vet_id"] == clinic["nurse"]["id"]


def test_book_cancelled_slot_frees_up(store, clinic):
    first = book(store, clinic)
    services.cancel_appointment(store, first["id"])
    assert book(store, clinic)["status"] == "scheduled"


@pytest.mark.parametrize("start,end", [
    ("2026-06-15T09:30", "2026-06-15T09:30"),  # zero length
    ("2026-06-15T10:00", "2026-06-15T09:00"),  # backwards
    ("2026-06-15T09:00", "2026-06-15T17:01"),  # over 8 hours
    ("not-a-date", "2026-06-15T09:30"),
])
def test_book_bad_window(store, clinic, start, end):
    with pytest.raises(ValidationError):
        book(store, clinic, start, end)


def test_book_exactly_eight_hours_ok(store, clinic):
    assert book(store, clinic, "2026-06-15T09:00",
                "2026-06-15T17:00")["status"] == "scheduled"


@pytest.mark.parametrize("status", ["deceased", "archived"])
def test_book_inactive_pet_conflict(store, clinic, status):
    services.set_pet_status(store, clinic["pet"]["id"], status)
    with pytest.raises(ConflictError):
        book(store, clinic)


def test_book_receptionist_rejected(store, clinic):
    receptionist = services.add_staff(store, "Front Desk", "receptionist")
    with pytest.raises(ValidationError):
        book(store, clinic, vet=receptionist)


def test_book_inactive_staff_conflict(store, clinic):
    services.set_staff_active(store, clinic["vet"]["id"], False)
    with pytest.raises(ConflictError):
        book(store, clinic)


def test_book_unknown_pet_and_vet(store, clinic):
    with pytest.raises(NotFoundError):
        services.book_appointment(store, 999, clinic["vet"]["id"],
                                  "2026-06-15T09:00", "2026-06-15T09:30")
    with pytest.raises(NotFoundError):
        services.book_appointment(store, clinic["pet"]["id"], 999,
                                  "2026-06-15T09:00", "2026-06-15T09:30")


def test_appointment_full_transition_path(store, clinic):
    appointment = book(store, clinic)
    for target in ("checked_in", "in_progress", "completed"):
        appointment = services.set_appointment_status(
            store, appointment["id"], target)
        assert appointment["status"] == target


@pytest.mark.parametrize("path,target", [
    ([], "completed"), ([], "in_progress"), ([], "scheduled"),
    (["checked_in"], "completed"), (["checked_in"], "scheduled"),
    (["cancelled"], "checked_in"), (["no_show"], "scheduled"),
    (["checked_in", "in_progress", "completed"], "cancelled"),
])
def test_appointment_illegal_transitions(store, clinic, path, target):
    appointment = book(store, clinic)
    for step in path:
        appointment = services.set_appointment_status(
            store, appointment["id"], step)
    with pytest.raises(ConflictError):
        services.set_appointment_status(store, appointment["id"], target)


def test_appointment_bad_status_value(store, clinic):
    appointment = book(store, clinic)
    with pytest.raises(ValidationError):
        services.set_appointment_status(store, appointment["id"], "done")


def test_reschedule_ok_and_conflict(store, clinic):
    first = book(store, clinic)
    second = book(store, clinic, "2026-06-15T10:00", "2026-06-15T10:30")
    moved = services.reschedule_appointment(
        store, second["id"], "2026-06-15T11:00", "2026-06-15T11:30")
    assert moved["starts_at"] == "2026-06-15T11:00"
    # Rescheduling onto its own slot is fine (excludes itself).
    same = services.reschedule_appointment(
        store, first["id"], "2026-06-15T09:00", "2026-06-15T09:30")
    assert same["starts_at"] == "2026-06-15T09:00"
    with pytest.raises(ConflictError):
        services.reschedule_appointment(
            store, second["id"], "2026-06-15T09:15", "2026-06-15T09:45")


def test_reschedule_terminal_conflict(store, clinic):
    appointment = book(store, clinic)
    services.cancel_appointment(store, appointment["id"])
    with pytest.raises(ConflictError):
        services.reschedule_appointment(
            store, appointment["id"],
            "2026-06-16T09:00", "2026-06-16T09:30")


# ---------------------------------------------------------------------------
# Visits and vaccinations
# ---------------------------------------------------------------------------

def test_record_visit_updates_pet_weight(store, clinic):
    visit = services.record_visit(
        store, clinic["pet"]["id"], TODAY, diagnosis="Healthy",
        vet_id=clinic["vet"]["id"], weight_kg=10.8)
    assert visit["weight_kg"] == 10.8
    assert store.get("pets", clinic["pet"]["id"])["weight_kg"] == 10.8


def test_record_visit_appointment_must_match_pet(store, clinic):
    other_pet = services.add_pet(store, clinic["owner"]["id"], "Other", "cat")
    appointment = book(store, clinic)
    with pytest.raises(ValidationError):
        services.record_visit(store, other_pet["id"], TODAY,
                              appointment_id=appointment["id"])


def test_record_visit_unknown_references(store, clinic):
    with pytest.raises(NotFoundError):
        services.record_visit(store, 999, TODAY)
    with pytest.raises(NotFoundError):
        services.record_visit(store, clinic["pet"]["id"], TODAY, vet_id=999)


@pytest.mark.parametrize("vaccine,given,expected_due", [
    ("rabies", "2026-01-15", "2029-01-15"),          # 36-month default
    ("feline_leukemia", "2026-01-15", "2027-01-15"),  # 12-month default
    ("bordetella", "2026-01-31", "2026-07-31"),       # 6-month default
    ("other", "2026-01-31", "2027-01-31"),            # 12-month default
])
def test_vaccination_default_due_dates(store, clinic, vaccine, given,
                                       expected_due):
    vacc = services.record_vaccination(store, clinic["pet"]["id"], vaccine,
                                       given)
    assert vacc["due_date"] == expected_due


def test_vaccination_explicit_validity_clamps_month_end(store, clinic):
    vacc = services.record_vaccination(
        store, clinic["pet"]["id"], "other", "2026-01-31", validity_months=1)
    assert vacc["due_date"] == "2026-02-28"


@pytest.mark.parametrize("months", [0, -3, 121, "12", True])
def test_vaccination_bad_validity(store, clinic, months):
    with pytest.raises(ValidationError):
        services.record_vaccination(store, clinic["pet"]["id"], "rabies",
                                    TODAY, validity_months=months)


def test_vaccination_bad_type_and_pet(store, clinic):
    with pytest.raises(ValidationError):
        services.record_vaccination(store, clinic["pet"]["id"], "magic", TODAY)
    with pytest.raises(NotFoundError):
        services.record_vaccination(store, 999, "rabies", TODAY)


# ---------------------------------------------------------------------------
# Supplies, charges, payments
# ---------------------------------------------------------------------------

def test_add_supply_and_duplicate_name(store):
    supply = services.add_supply(store, "Bandage", unit="roll", stock_qty=10,
                                 reorder_level=2, unit_price_cents=350)
    assert supply["stock_qty"] == 10
    with pytest.raises(ConflictError):
        services.add_supply(store, "bandage")


@pytest.mark.parametrize("kwargs", [
    {"stock_qty": -1}, {"reorder_level": -1},
    {"unit_price_cents": -5}, {"unit_price_cents": 1.5},
    {"stock_qty": True},
])
def test_add_supply_validation(store, kwargs):
    with pytest.raises(ValidationError):
        services.add_supply(store, "Item", **kwargs)


def test_adjust_stock(store):
    supply = services.add_supply(store, "Syringe", stock_qty=10)
    assert services.adjust_stock(store, supply["id"], 5)["stock_qty"] == 15
    assert services.adjust_stock(store, supply["id"], -15)["stock_qty"] == 0
    with pytest.raises(ConflictError):
        services.adjust_stock(store, supply["id"], -1)
    assert store.get("supplies", supply["id"])["stock_qty"] == 0


def test_adjust_stock_bad_delta(store):
    supply = services.add_supply(store, "Syringe", stock_qty=10)
    with pytest.raises(ValidationError):
        services.adjust_stock(store, supply["id"], 1.5)
    with pytest.raises(NotFoundError):
        services.adjust_stock(store, 999, 1)


def test_use_supply_without_charge(store, clinic):
    supply = services.add_supply(store, "Gloves", stock_qty=10,
                                 unit_price_cents=100)
    result = services.use_supply(store, supply["id"], 3)
    assert result["stock_qty"] == 7
    assert result["charge_id"] is None
    assert result["charged_cents"] == 0
    assert store.pet_balance_cents(clinic["pet"]["id"]) == 0


def test_use_supply_with_charge(store, clinic):
    supply = services.add_supply(store, "Bandage", stock_qty=10,
                                 unit_price_cents=350)
    result = services.use_supply(store, supply["id"], 2,
                                 pet_id=clinic["pet"]["id"], charge=True,
                                 charge_date=TODAY)
    assert result["stock_qty"] == 8
    assert result["charged_cents"] == 700
    charge = store.get("charges", result["charge_id"])
    assert charge["total_cents"] == 700
    assert charge["description"] == "Supply: Bandage"
    assert store.pet_balance_cents(clinic["pet"]["id"]) == 700


def test_use_supply_never_negative_and_no_partial_charge(store, clinic):
    supply = services.add_supply(store, "Bandage", stock_qty=1,
                                 unit_price_cents=350)
    with pytest.raises(ConflictError):
        services.use_supply(store, supply["id"], 2,
                            pet_id=clinic["pet"]["id"], charge=True,
                            charge_date=TODAY)
    assert store.get("supplies", supply["id"])["stock_qty"] == 1
    assert store.list_charges() == []


def test_use_supply_charge_requires_pet(store):
    supply = services.add_supply(store, "Bandage", stock_qty=5)
    with pytest.raises(ValidationError):
        services.use_supply(store, supply["id"], 1, charge=True)
    with pytest.raises(ValidationError):
        services.use_supply(store, supply["id"], 0)


def test_add_charge_total_and_balance(store, clinic):
    charge = services.add_charge(store, clinic["pet"]["id"], "X-ray", 2,
                                 4500, TODAY)
    assert charge["total_cents"] == 9000
    assert charge["voided"] == 0
    assert store.pet_balance_cents(clinic["pet"]["id"]) == 9000


@pytest.mark.parametrize("kwargs", [
    {"qty": 0}, {"qty": -1}, {"unit_price_cents": -1},
    {"unit_price_cents": 9.99}, {"description": " "},
    {"charge_date": "15/06/2026"},
])
def test_add_charge_validation(store, clinic, kwargs):
    args = {"description": "Item", "qty": 1, "unit_price_cents": 100,
            "charge_date": TODAY}
    args.update(kwargs)
    with pytest.raises(ValidationError):
        services.add_charge(store, clinic["pet"]["id"], **args)


def test_add_charge_overflow_guard(store, clinic):
    with pytest.raises(ValidationError):
        services.add_charge(store, clinic["pet"]["id"], "Huge",
                            domain.MAX_CENTS, domain.MAX_CENTS, TODAY)


def test_add_charge_visit_must_match_pet(store, clinic):
    other_pet = services.add_pet(store, clinic["owner"]["id"], "Other", "cat")
    visit = services.record_visit(store, clinic["pet"]["id"], TODAY)
    with pytest.raises(ValidationError):
        services.add_charge(store, other_pet["id"], "Item", 1, 100, TODAY,
                            visit_id=visit["id"])


def test_void_charge_updates_balance(store, clinic):
    charge = services.add_charge(store, clinic["pet"]["id"], "X-ray", 1,
                                 9000, TODAY)
    voided = services.void_charge(store, charge["id"])
    assert voided["voided"] == 1
    assert store.pet_balance_cents(clinic["pet"]["id"]) == 0
    with pytest.raises(ConflictError):
        services.void_charge(store, charge["id"])
    with pytest.raises(NotFoundError):
        services.void_charge(store, 999)


def test_record_payment_and_overpayment_credit(store, clinic):
    services.add_charge(store, clinic["pet"]["id"], "Checkup", 1, 5000, TODAY)
    payment = services.record_payment(store, clinic["pet"]["id"], 7000,
                                      "card", TODAY)
    assert payment["amount_cents"] == 7000
    assert store.pet_balance_cents(clinic["pet"]["id"]) == -2000


@pytest.mark.parametrize("amount,method", [
    (0, "cash"), (-100, "cash"), (10.5, "cash"), (True, "cash"),
    (100, "barter"),
])
def test_record_payment_validation(store, clinic, amount, method):
    with pytest.raises(ValidationError):
        services.record_payment(store, clinic["pet"]["id"], amount, method,
                                TODAY)


def test_pet_detail(store, clinic):
    book(store, clinic)
    services.record_visit(store, clinic["pet"]["id"], TODAY)
    services.record_vaccination(store, clinic["pet"]["id"], "rabies", TODAY)
    charge = services.add_charge(store, clinic["pet"]["id"], "Checkup", 1,
                                 5000, TODAY)
    services.void_charge(store, charge["id"])
    services.add_charge(store, clinic["pet"]["id"], "Lab", 1, 3000, TODAY)
    services.record_payment(store, clinic["pet"]["id"], 1000, "cash", TODAY)

    detail = services.pet_detail(store, clinic["pet"]["id"])
    assert detail["pet"]["id"] == clinic["pet"]["id"]
    assert detail["owner"]["id"] == clinic["owner"]["id"]
    assert len(detail["appointments"]) == 1
    assert len(detail["visits"]) == 1
    assert len(detail["vaccinations"]) == 1
    assert len(detail["charges"]) == 2  # voided charges are shown
    assert len(detail["payments"]) == 1
    assert detail["balance_cents"] == 2000
    assert detail["age_years"] is not None and detail["age_years"] > 0


def test_pet_detail_no_birth_date_and_not_found(store, clinic):
    pet = services.add_pet(store, clinic["owner"]["id"], "No Age", "cat")
    assert services.pet_detail(store, pet["id"])["age_years"] is None
    with pytest.raises(NotFoundError):
        services.pet_detail(store, 999)


def test_mutations_are_logged(store, clinic):
    book(store, clinic)
    services.add_charge(store, clinic["pet"]["id"], "Checkup", 1, 100, TODAY)
    actions = {(e["entity"], e["action"]) for e in store.list_events()}
    assert ("owner", "created") in actions
    assert ("pet", "created") in actions
    assert ("appointment", "booked") in actions
    assert ("charge", "created") in actions


# ---------------------------------------------------------------------------
# Reports: hand-checked scenario
# ---------------------------------------------------------------------------

@pytest.fixture()
def report_clinic(store):
    """Scenario with hand-checked dashboard numbers for 2026-06-15."""
    owner_a = services.add_owner(store, "Owner A")
    owner_b = services.add_owner(store, "Owner B")
    owner_c = services.add_owner(store, "Owner C")
    services.archive_owner(store, owner_c["id"])
    pet1 = services.add_pet(store, owner_a["id"], "Pet One", "dog")
    pet2 = services.add_pet(store, owner_a["id"], "Pet Two", "cat")
    pet3 = services.add_pet(store, owner_b["id"], "Pet Three", "dog")
    pet4 = services.add_pet(store, owner_b["id"], "Pet Four", "cat")
    vet = services.add_staff(store, "Vet A", "vet")
    nurse = services.add_staff(store, "Nurse A", "nurse")

    def appt(pet, staff, day, start="09:00", end="09:30"):
        return services.book_appointment(
            store, pet["id"], staff["id"], f"{day}T{start}", f"{day}T{end}")

    appt(pet1, vet, TODAY)                                   # today
    cancelled = appt(pet2, nurse, TODAY, "10:00", "10:30")   # today, cancelled
    services.cancel_appointment(store, cancelled["id"])
    appt(pet1, vet, "2026-06-16")                            # upcoming
    appt(pet2, vet, "2026-06-22")                            # today+7, upcoming
    appt(pet3, vet, "2026-06-23")                            # today+8, excluded

    # Overdue (due 2026-06-01), due in 16 days, current, deceased overdue.
    services.record_vaccination(store, pet1["id"], "rabies", "2023-06-01")
    services.record_vaccination(store, pet2["id"], "other", "2025-07-01",
                                validity_months=12)
    services.record_vaccination(store, pet3["id"], "rabies", "2026-06-01")
    services.record_vaccination(store, pet4["id"], "rabies", "2023-01-01")
    # Marked deceased after its vaccination: deceased pets cannot
    # receive new vaccinations, and the dashboard must exclude it.
    services.set_pet_status(store, pet4["id"], "deceased")

    services.add_charge(store, pet1["id"], "Checkup", 1, 10000, "2026-06-10")
    services.record_payment(store, pet1["id"], 4000, "card", "2026-06-10")
    services.add_charge(store, pet2["id"], "Checkup", 1, 5000, "2026-05-20")
    services.record_payment(store, pet2["id"], 7000, "cash", "2026-05-20")
    services.add_charge(store, pet3["id"], "Checkup", 1, 3000, "2026-06-12")
    # Old payment outside the 30-day revenue window.
    services.record_payment(store, pet4["id"], 999, "cash", "2026-05-01")

    services.add_supply(store, "Low One", stock_qty=2, reorder_level=5)
    services.add_supply(store, "Low Two", stock_qty=5, reorder_level=5)
    services.add_supply(store, "Fine", stock_qty=50, reorder_level=5)
    return locals()


def test_dashboard_hand_checked(store, report_clinic):
    data = reports.dashboard(store, TODAY)
    assert data["owners"] == 2                 # archived owner excluded
    assert data["pets_active"] == 3            # deceased excluded
    assert data["appointments_today"] == 1     # cancelled excluded
    assert data["appointments_upcoming_7d"] == 2
    assert data["vaccinations_overdue"] == 1   # deceased pet excluded
    assert data["vaccinations_due_30d"] == 1
    assert data["total_arrears_cents"] == 9000  # 6000 + 3000, credit ignored
    assert data["pets_in_arrears"] == 2
    assert data["low_stock_items"] == 2
    assert data["revenue_30d_cents"] == 11000   # 4000 + 7000, old excluded


def test_dashboard_empty_store(store):
    data = reports.dashboard(store, TODAY)
    assert data["owners"] == 0
    assert data["total_arrears_cents"] == 0
    assert data["revenue_30d_cents"] == 0


def test_vaccination_due_latest_only(store, clinic):
    # Old rabies shot would be overdue, but a newer one supersedes it.
    services.record_vaccination(store, clinic["pet"]["id"], "rabies",
                                "2020-01-01")
    services.record_vaccination(store, clinic["pet"]["id"], "rabies",
                                "2026-06-01")
    assert reports.vaccination_due(store, TODAY) == []
    # A different vaccine type that is overdue still shows.
    services.record_vaccination(store, clinic["pet"]["id"], "bordetella",
                                "2025-01-01")
    rows = reports.vaccination_due(store, TODAY)
    assert len(rows) == 1
    assert rows[0]["vaccine_type"] == "bordetella"
    assert rows[0]["due_date"] == "2025-07-01"
    assert rows[0]["days_until_due"] < 0
    assert rows[0]["pet_name"] == "Test Pet"
    assert rows[0]["owner_name"] == "Test Owner"


def test_vaccination_due_window_and_sorting(store, report_clinic):
    rows = reports.vaccination_due(store, TODAY, within_days=30)
    assert [r["pet_name"] for r in rows] == ["Pet One", "Pet Two"]
    assert rows[0]["days_until_due"] == -14
    assert rows[1]["days_until_due"] == 16
    only_overdue = reports.vaccination_due(store, TODAY, within_days=0)
    assert [r["pet_name"] for r in only_overdue] == ["Pet One"]
    with pytest.raises(ValidationError):
        reports.vaccination_due(store, TODAY, within_days=-1)


def test_arrears_sorted_with_last_payment(store, report_clinic):
    rows = reports.arrears(store)
    assert [(r["pet_name"], r["balance_cents"]) for r in rows] == [
        ("Pet One", 6000), ("Pet Three", 3000)]
    assert rows[0]["owner_name"] == "Owner A"
    assert rows[0]["last_payment_date"] == "2026-06-10"
    assert rows[1]["last_payment_date"] is None


def test_schedule_enriched_and_sorted(store, report_clinic):
    rows = reports.schedule(store, TODAY)
    assert len(rows) == 2  # includes the cancelled appointment
    assert rows[0]["starts_at"] < rows[1]["starts_at"]
    assert rows[0]["pet_name"] == "Pet One"
    assert rows[0]["owner_name"] == "Owner A"
    assert rows[0]["vet_name"] == "Vet A"
    assert reports.schedule(store, "2026-06-20") == []
    with pytest.raises(ValidationError):
        reports.schedule(store, "June 15")


def test_revenue_report(store, report_clinic):
    data = reports.revenue(store, "2026-06-01", "2026-06-15")
    assert data["payments_total_cents"] == 4000
    assert data["charges_total_cents"] == 13000
    assert data["by_method"] == {"card": 4000}
    assert len(data["by_day"]) == 15
    june10 = next(d for d in data["by_day"] if d["date"] == "2026-06-10")
    assert june10 == {"date": "2026-06-10", "payments_cents": 4000,
                      "charges_cents": 10000}
    june11 = next(d for d in data["by_day"] if d["date"] == "2026-06-11")
    assert june11["payments_cents"] == 0 and june11["charges_cents"] == 0


def test_revenue_excludes_voided_and_validates_range(store, clinic):
    charge = services.add_charge(store, clinic["pet"]["id"], "Item", 1,
                                 5000, TODAY)
    services.void_charge(store, charge["id"])
    data = reports.revenue(store, TODAY, TODAY)
    assert data["charges_total_cents"] == 0
    with pytest.raises(ValidationError):
        reports.revenue(store, "2026-06-15", "2026-06-01")


def test_low_stock_sorted(store, report_clinic):
    rows = reports.low_stock(store)
    assert [r["name"] for r in rows] == ["Low One", "Low Two"]


def test_vet_workload(store, clinic):
    other_vet = services.add_staff(store, "Another Vet", "vet")
    done = book(store, clinic, "2026-06-10T09:00", "2026-06-10T09:30")
    for target in ("checked_in", "in_progress", "completed"):
        services.set_appointment_status(store, done["id"], target)
    missed = book(store, clinic, "2026-06-11T09:00", "2026-06-11T09:30")
    services.set_appointment_status(store, missed["id"], "no_show")
    book(store, clinic, "2026-07-01T09:00", "2026-07-01T09:30")  # out of range
    services.record_visit(store, clinic["pet"]["id"], "2026-06-10",
                          vet_id=clinic["vet"]["id"])

    rows = reports.vet_workload(store, "2026-06-01", "2026-06-30")
    by_name = {r["vet_name"]: r for r in rows}
    assert set(by_name) == {"Test Vet", "Another Vet"}  # nurse excluded
    vet_row = by_name["Test Vet"]
    assert vet_row["appointments_total"] == 2
    assert vet_row["appointments_by_status"]["completed"] == 1
    assert vet_row["appointments_by_status"]["no_show"] == 1
    assert vet_row["completed_visits"] == 1
    assert by_name["Another Vet"]["appointments_total"] == 0
    assert other_vet["role"] == "vet"


def test_no_show_rate(store, clinic):
    for day, path in [
        ("2026-06-10", ["checked_in", "in_progress", "completed"]),
        ("2026-06-11", ["checked_in", "in_progress", "completed"]),
        ("2026-06-12", ["no_show"]),
        ("2026-06-13", ["cancelled"]),
        ("2026-06-14", []),  # still scheduled
    ]:
        appointment = book(store, clinic, f"{day}T09:00", f"{day}T09:30")
        for target in path:
            services.set_appointment_status(store, appointment["id"], target)
    data = reports.no_show_rate(store, "2026-06-01", "2026-06-30")
    assert data["completed"] == 2
    assert data["no_show"] == 1
    assert data["cancelled"] == 1
    assert data["finished"] == 3
    assert data["rate"] == pytest.approx(1 / 3)


def test_no_show_rate_none_when_nothing_finished(store, clinic):
    book(store, clinic)
    data = reports.no_show_rate(store, "2026-06-01", "2026-06-30")
    assert data["finished"] == 0
    assert data["rate"] is None
    with pytest.raises(ValidationError):
        reports.no_show_rate(store, "2026-06-30", "2026-06-01")


# ---------------------------------------------------------------------------
# Demo seed
# ---------------------------------------------------------------------------

def test_seed_demo_counts_and_dashboard(store):
    counts = services.seed_demo(store, base_date=TODAY)
    assert counts == {"owners": 3, "pets": 4, "staff": 4, "appointments": 6,
                      "visits": 1, "vaccinations": 4, "supplies": 3,
                      "charges": 4, "payments": 3}
    data = reports.dashboard(store, TODAY)
    assert data["owners"] == 3
    assert data["pets_active"] == 4
    assert data["appointments_today"] == 1
    assert data["appointments_upcoming_7d"] == 2
    assert data["vaccinations_overdue"] == 1
    assert data["vaccinations_due_30d"] == 1
    assert data["total_arrears_cents"] == 10500
    assert data["pets_in_arrears"] == 1
    assert data["low_stock_items"] == 1
    assert data["revenue_30d_cents"] == 25000
    rows = reports.arrears(store)
    assert rows[0]["pet_name"] == "Demo Pet Alpha"
    assert rows[0]["balance_cents"] == 10500


def test_seed_demo_refuses_non_empty(store, clinic):
    with pytest.raises(ConflictError):
        services.seed_demo(store, base_date=TODAY)


def test_seed_demo_default_base_date(store):
    counts = services.seed_demo(store)
    assert counts["owners"] == 3
    with pytest.raises(ConflictError):
        services.seed_demo(store)
