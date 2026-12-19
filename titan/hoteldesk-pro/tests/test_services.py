"""Tests for hoteldesk.services (HotelService)."""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hoteldesk.errors import ConflictError, NotFoundError, ValidationError
from hoteldesk.services import HotelService
from hoteldesk.store import Store


@pytest.fixture()
def svc(tmp_path):
    store = Store(str(tmp_path / "hotel.db"))
    service = HotelService(store)
    yield service
    store.close()


@pytest.fixture()
def hotel(svc):
    """A small fictional property: 10% tax, two types, three rooms, guests."""
    svc.update_settings(property_name="Test Hotel", currency="USD", tax_bp=1000)
    double = svc.add_room_type("Double", 2, "100.00", "Double bed")
    single = svc.add_room_type("Single", 1, "50.00")
    room101 = svc.add_room(double["id"], "101", floor=1)
    room102 = svc.add_room(double["id"], "102", floor=1)
    room103 = svc.add_room(single["id"], "103", floor=1)
    alice = svc.add_guest("Alice Example", "alice@example.com")
    bob = svc.add_guest("Bob Sample", "bob@example.com")
    return {
        "svc": svc,
        "double": double,
        "single": single,
        "r101": room101,
        "r102": room102,
        "r103": room103,
        "alice": alice,
        "bob": bob,
    }


def book(hotel, room="r101", guest="alice", check_in="2027-03-10",
         check_out="2027-03-12", **kwargs):
    return hotel["svc"].create_reservation(
        hotel[guest]["id"], hotel[room]["id"], check_in, check_out, **kwargs
    )


# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------

def test_default_settings(svc):
    settings = svc.get_settings()
    assert settings["property_name"] == "My Hotel"
    assert settings["currency"] == "USD"
    assert settings["tax_bp"] == 0


def test_update_settings_partial_and_persisted(svc):
    updated = svc.update_settings(property_name="Seaside Inn", tax_bp=1250)
    assert updated["property_name"] == "Seaside Inn"
    assert updated["currency"] == "USD"
    assert updated["tax_bp"] == 1250
    assert svc.get_settings() == updated


def test_update_settings_currency_uppercased(svc):
    assert svc.update_settings(currency="eur")["currency"] == "EUR"


@pytest.mark.parametrize("kwargs", [
    {"property_name": "   "},
    {"currency": "US1"},
    {"currency": ""},
    {"tax_bp": -1},
    {"tax_bp": 10001},
    {"tax_bp": 1.5},
    {"tax_bp": True},
])
def test_update_settings_rejects_bad_values(svc, kwargs):
    with pytest.raises(ValidationError):
        svc.update_settings(**kwargs)


def test_update_settings_no_args_is_noop(svc):
    assert svc.update_settings() == svc.get_settings()


# ----------------------------------------------------------------------
# Room types and rooms
# ----------------------------------------------------------------------

def test_add_and_get_room_type(hotel):
    double = hotel["double"]
    assert double["capacity"] == 2
    assert double["base_rate_cents"] == 10000
    assert hotel["svc"].get_room_type(double["id"])["name"] == "Double"
    assert [t["name"] for t in hotel["svc"].list_room_types()] == ["Double", "Single"]


def test_duplicate_room_type_name_conflicts_case_insensitive(svc):
    svc.add_room_type("Double", 2, "100.00")
    with pytest.raises(ConflictError):
        svc.add_room_type("double", 2, "90.00")


@pytest.mark.parametrize("capacity,rate", [(0, "10.00"), (-1, "10.00"),
                                           (2, "-5.00"), (2, "1.234"),
                                           (2, 10.5), ("two", "10.00")])
def test_add_room_type_validation(svc, capacity, rate):
    with pytest.raises(ValidationError):
        svc.add_room_type("X", capacity, rate)


def test_get_missing_room_type(svc):
    with pytest.raises(NotFoundError):
        svc.get_room_type(999)


def test_add_room_and_duplicate_number(hotel):
    svc = hotel["svc"]
    assert svc.get_room(hotel["r101"]["id"])["number"] == "101"
    with pytest.raises(ConflictError):
        svc.add_room(hotel["single"]["id"], "101")


def test_add_room_unknown_type(hotel):
    with pytest.raises(NotFoundError):
        hotel["svc"].add_room(999, "999")


def test_add_room_bad_status(hotel):
    with pytest.raises(ValidationError):
        hotel["svc"].add_room(hotel["double"]["id"], "104", status="spotless")


def test_list_rooms_filter_and_set_status(hotel):
    svc = hotel["svc"]
    svc.set_room_status(hotel["r102"]["id"], "dirty")
    assert [r["number"] for r in svc.list_rooms(status="dirty")] == ["102"]
    assert len(svc.list_rooms()) == 3
    assert svc.set_room_status(hotel["r102"]["id"], "clean")["status"] == "clean"
    with pytest.raises(ValidationError):
        svc.list_rooms(status="bogus")
    with pytest.raises(NotFoundError):
        svc.set_room_status(999, "clean")


# ----------------------------------------------------------------------
# Rate rules and pricing
# ----------------------------------------------------------------------

def test_nightly_rate_falls_back_to_base(hotel):
    svc = hotel["svc"]
    assert svc.nightly_rate_cents(hotel["double"]["id"], "2027-03-10") == 10000


def test_rate_rule_applies_only_inside_range(hotel):
    svc = hotel["svc"]
    svc.add_rate_rule(hotel["double"]["id"], "Spring", "2027-03-11",
                      "2027-03-20", "150.00")
    assert svc.nightly_rate_cents(hotel["double"]["id"], "2027-03-10") == 10000
    assert svc.nightly_rate_cents(hotel["double"]["id"], "2027-03-11") == 15000
    assert svc.nightly_rate_cents(hotel["double"]["id"], "2027-03-20") == 15000
    assert svc.nightly_rate_cents(hotel["double"]["id"], "2027-03-21") == 10000


def test_rate_rule_highest_priority_wins(hotel):
    svc = hotel["svc"]
    svc.add_rate_rule(hotel["double"]["id"], "Low", "2027-03-01",
                      "2027-03-31", "110.00", priority=1)
    svc.add_rate_rule(hotel["double"]["id"], "High", "2027-03-01",
                      "2027-03-31", "180.00", priority=5)
    assert svc.nightly_rate_cents(hotel["double"]["id"], "2027-03-10") == 18000


def test_rate_rule_priority_tie_latest_wins(hotel):
    svc = hotel["svc"]
    svc.add_rate_rule(hotel["double"]["id"], "First", "2027-03-01",
                      "2027-03-31", "110.00", priority=3)
    svc.add_rate_rule(hotel["double"]["id"], "Second", "2027-03-01",
                      "2027-03-31", "130.00", priority=3)
    assert svc.nightly_rate_cents(hotel["double"]["id"], "2027-03-10") == 13000


def test_rate_rule_validation_and_delete(hotel):
    svc = hotel["svc"]
    with pytest.raises(ValidationError):
        svc.add_rate_rule(hotel["double"]["id"], "Bad", "2027-03-20",
                          "2027-03-01", "10.00")
    rule = svc.add_rate_rule(hotel["double"]["id"], "Spring", "2027-03-01",
                             "2027-03-31", "150.00")
    assert [r["id"] for r in svc.list_rate_rules(hotel["double"]["id"])] == [rule["id"]]
    assert svc.list_rate_rules(hotel["single"]["id"]) == []
    deleted = svc.delete_rate_rule(rule["id"])
    assert deleted["id"] == rule["id"]
    assert svc.list_rate_rules() == []
    with pytest.raises(NotFoundError):
        svc.delete_rate_rule(rule["id"])


def test_quote_with_rate_rule_and_tax(hotel):
    svc = hotel["svc"]
    # Second night (2027-03-11) is covered by the rule; first is base.
    svc.add_rate_rule(hotel["double"]["id"], "Spring", "2027-03-11",
                      "2027-03-20", "150.00")
    quote = svc.quote(hotel["double"]["id"], "2027-03-10", "2027-03-12")
    assert quote["nights"] == 2
    assert quote["per_night"] == [
        {"date": "2027-03-10", "rate_cents": 10000},
        {"date": "2027-03-11", "rate_cents": 15000},
    ]
    assert quote["room_total_cents"] == 25000
    assert quote["tax_cents"] == 2500  # 10%
    assert quote["grand_total_cents"] == 27500


def test_quote_tax_rounding_half_up(svc):
    svc.update_settings(tax_bp=1000)
    odd = svc.add_room_type("Odd", 1, "10.05")
    quote = svc.quote(odd["id"], "2027-03-10", "2027-03-11")
    assert quote["room_total_cents"] == 1005
    assert quote["tax_cents"] == 101  # 100.5 rounds up


def test_quote_no_tax_by_default(svc):
    plain = svc.add_room_type("Plain", 1, "80.00")
    quote = svc.quote(plain["id"], "2027-03-10", "2027-03-13")
    assert quote["tax_cents"] == 0
    assert quote["grand_total_cents"] == 24000


@pytest.mark.parametrize("check_in,check_out", [
    ("2027-03-10", "2027-03-10"),
    ("2027-03-12", "2027-03-10"),
    ("10/03/2027", "2027-03-12"),
    ("2027-02-30", "2027-03-12"),
])
def test_quote_rejects_bad_dates(hotel, check_in, check_out):
    with pytest.raises(ValidationError):
        hotel["svc"].quote(hotel["double"]["id"], check_in, check_out)


# ----------------------------------------------------------------------
# Guests
# ----------------------------------------------------------------------

def test_guest_crud_and_search(hotel):
    svc = hotel["svc"]
    carol = svc.add_guest("Carol Demo", "carol@example.com", "+1-555-0103")
    assert svc.get_guest(carol["id"])["full_name"] == "Carol Demo"
    assert [g["full_name"] for g in svc.list_guests(search="alice")] == ["Alice Example"]
    assert [g["full_name"] for g in svc.list_guests(search="EXAMPLE.COM")] == [
        "Alice Example", "Bob Sample", "Carol Demo"]
    assert svc.list_guests(search="nobody") == []
    assert len(svc.list_guests()) == 3


def test_guest_search_escapes_like_wildcards(hotel):
    assert hotel["svc"].list_guests(search="%") == []
    assert hotel["svc"].list_guests(search="_lice") == []


def test_guest_validation(hotel):
    svc = hotel["svc"]
    with pytest.raises(ValidationError):
        svc.add_guest("  ")
    with pytest.raises(ValidationError):
        svc.add_guest("Dave", email="not-an-email")
    with pytest.raises(NotFoundError):
        svc.get_guest(999)


# ----------------------------------------------------------------------
# Availability
# ----------------------------------------------------------------------

def test_available_rooms_basic_and_capacity(hotel):
    svc = hotel["svc"]
    rooms = svc.available_rooms("2027-03-10", "2027-03-12", guests=1)
    assert [r["number"] for r in rooms] == ["101", "102", "103"]
    rooms = svc.available_rooms("2027-03-10", "2027-03-12", guests=2)
    assert [r["number"] for r in rooms] == ["101", "102"]
    rooms = svc.available_rooms("2027-03-10", "2027-03-12", guests=1,
                                room_type_id=hotel["single"]["id"])
    assert [r["number"] for r in rooms] == ["103"]


def test_available_rooms_excludes_booked_and_out_of_order(hotel):
    svc = hotel["svc"]
    book(hotel)  # 101, 2027-03-10..12
    svc.set_room_status(hotel["r102"]["id"], "out_of_order")
    rooms = svc.available_rooms("2027-03-11", "2027-03-13", guests=1)
    assert [r["number"] for r in rooms] == ["103"]
    # Back-to-back stay starting on checkout day: 101 is free again.
    rooms = svc.available_rooms("2027-03-12", "2027-03-14", guests=2)
    assert [r["number"] for r in rooms] == ["101"]


def test_available_rooms_cancelled_frees_room(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    svc.cancel_reservation(reservation["id"], cancel_date="2027-03-01")
    rooms = svc.available_rooms("2027-03-10", "2027-03-12", guests=2)
    assert "101" in [r["number"] for r in rooms]


def test_available_rooms_validation(hotel):
    svc = hotel["svc"]
    with pytest.raises(ValidationError):
        svc.available_rooms("2027-03-12", "2027-03-10")
    with pytest.raises(ValidationError):
        svc.available_rooms("2027-03-10", "2027-03-12", guests=0)
    with pytest.raises(NotFoundError):
        svc.available_rooms("2027-03-10", "2027-03-12", room_type_id=999)


# ----------------------------------------------------------------------
# Creating reservations
# ----------------------------------------------------------------------

def test_create_reservation_totals_charges_and_deposit(hotel):
    svc = hotel["svc"]
    reservation = book(hotel, deposit="50.00", adults=2, channel="ota")
    assert reservation["status"] == "reserved"
    assert reservation["total_room_cents"] == 20000
    assert reservation["tax_cents"] == 2000
    assert reservation["deposit_cents"] == 5000
    folio = svc.folio(reservation["id"])
    assert [(c["kind"], c["amount_cents"]) for c in folio["charges"]] == [
        ("room", 20000), ("tax", 2000)]
    assert folio["payments_total_cents"] == 5000
    assert folio["payments"][0]["method"] == "other"
    assert folio["payments"][0]["reference"] == "deposit"
    assert folio["balance_cents"] == 22000 - 5000


def test_create_reservation_no_tax_no_deposit(hotel):
    svc = hotel["svc"]
    svc.update_settings(tax_bp=0)
    reservation = book(hotel, room="r103", check_out="2027-03-11")
    folio = svc.folio(reservation["id"])
    assert [c["kind"] for c in folio["charges"]] == ["room"]
    assert folio["payments"] == []
    assert folio["balance_cents"] == 5000


def test_create_reservation_uses_rate_rules(hotel):
    svc = hotel["svc"]
    svc.add_rate_rule(hotel["double"]["id"], "Spring", "2027-03-11",
                      "2027-03-31", "150.00")
    reservation = book(hotel)
    assert reservation["total_room_cents"] == 10000 + 15000
    assert reservation["tax_cents"] == 2500


@pytest.mark.parametrize("check_in,check_out", [
    ("2027-03-09", "2027-03-11"),   # overlaps first night
    ("2027-03-11", "2027-03-13"),   # overlaps second night
    ("2027-03-10", "2027-03-12"),   # identical
    ("2027-03-09", "2027-03-13"),   # enclosing
    ("2027-03-10", "2027-03-11"),   # enclosed
])
def test_create_reservation_overlap_conflicts(hotel, check_in, check_out):
    book(hotel)
    with pytest.raises(ConflictError):
        book(hotel, guest="bob", check_in=check_in, check_out=check_out)


@pytest.mark.parametrize("check_in,check_out", [
    ("2027-03-08", "2027-03-10"),   # ends on check-in day
    ("2027-03-12", "2027-03-14"),   # starts on checkout day
])
def test_create_reservation_back_to_back_allowed(hotel, check_in, check_out):
    book(hotel)
    other = book(hotel, guest="bob", check_in=check_in, check_out=check_out)
    assert other["status"] == "reserved"


def test_create_reservation_other_room_same_dates_ok(hotel):
    book(hotel)
    other = book(hotel, room="r102", guest="bob")
    assert other["room_id"] == hotel["r102"]["id"]


def test_create_reservation_capacity_enforced(hotel):
    with pytest.raises(ValidationError):
        book(hotel, adults=2, children=1)          # Double capacity is 2
    with pytest.raises(ValidationError):
        book(hotel, room="r103", adults=2)         # Single capacity is 1
    ok = book(hotel, adults=1, children=1)
    assert ok["adults"] + ok["children"] == 2


def test_create_reservation_out_of_order_conflicts(hotel):
    hotel["svc"].set_room_status(hotel["r101"]["id"], "out_of_order")
    with pytest.raises(ConflictError):
        book(hotel)


@pytest.mark.parametrize("kwargs", [
    {"adults": 0}, {"children": -1}, {"channel": "carrier_pigeon"},
    {"deposit": "-1.00"}, {"deposit": "1.999"},
])
def test_create_reservation_validation(hotel, kwargs):
    with pytest.raises(ValidationError):
        book(hotel, **kwargs)


def test_create_reservation_unknown_guest_or_room(hotel):
    svc = hotel["svc"]
    with pytest.raises(NotFoundError):
        svc.create_reservation(999, hotel["r101"]["id"], "2027-03-10", "2027-03-11")
    with pytest.raises(NotFoundError):
        svc.create_reservation(hotel["alice"]["id"], 999, "2027-03-10", "2027-03-11")


def test_list_reservations_filters(hotel):
    svc = hotel["svc"]
    first = book(hotel)
    book(hotel, room="r102", guest="bob", check_in="2027-04-01",
         check_out="2027-04-03")
    svc.cancel_reservation(first["id"], cancel_date="2027-03-01")
    assert len(svc.list_reservations()) == 2
    assert [r["id"] for r in svc.list_reservations(status="cancelled")] == [first["id"]]
    assert len(svc.list_reservations(from_date="2027-03-15")) == 1
    assert len(svc.list_reservations(to_date="2027-03-15")) == 1
    with pytest.raises(ValidationError):
        svc.list_reservations(status="bogus")


# ----------------------------------------------------------------------
# Cancel / no-show fees
# ----------------------------------------------------------------------

def test_cancel_early_no_fee(hotel):
    svc = hotel["svc"]
    reservation = book(hotel, deposit="50.00")
    cancelled = svc.cancel_reservation(reservation["id"], cancel_date="2027-03-03")
    assert cancelled["status"] == "cancelled"          # exactly 7 days before
    assert cancelled["cancellation_fee_cents"] == 0
    folio = svc.folio(reservation["id"])
    assert folio["charges"] == []                       # room+tax voided
    assert folio["balance_cents"] == -5000              # deposit refund owed


def test_cancel_mid_window_half_room_total(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)                           # room total 20000
    cancelled = svc.cancel_reservation(reservation["id"], cancel_date="2027-03-06")
    assert cancelled["cancellation_fee_cents"] == 10000  # 4 days before: 50%
    folio = svc.folio(reservation["id"])
    assert [(c["kind"], c["amount_cents"]) for c in folio["charges"]] == [
        ("cancellation_fee", 10000)]
    assert folio["balance_cents"] == 10000


def test_cancel_late_first_night_fee(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    cancelled = svc.cancel_reservation(reservation["id"], cancel_date="2027-03-09")
    assert cancelled["cancellation_fee_cents"] == 10000  # first night rate
    reservation2 = book(hotel, room="r102", guest="bob")
    cancelled2 = svc.cancel_reservation(reservation2["id"], cancel_date="2027-03-11")
    assert cancelled2["cancellation_fee_cents"] == 10000  # after check-in day


def test_cancel_fee_uses_rate_rule_first_night(hotel):
    svc = hotel["svc"]
    svc.add_rate_rule(hotel["double"]["id"], "Peak", "2027-03-10",
                      "2027-03-10", "175.00")
    reservation = book(hotel)
    cancelled = svc.cancel_reservation(reservation["id"], cancel_date="2027-03-10")
    assert cancelled["cancellation_fee_cents"] == 17500


@pytest.mark.parametrize("setup", ["cancelled", "checked_in", "checked_out", "no_show"])
def test_cancel_only_from_reserved(hotel, setup):
    svc = hotel["svc"]
    reservation = book(hotel)
    if setup == "cancelled":
        svc.cancel_reservation(reservation["id"], cancel_date="2027-03-01")
    elif setup == "checked_in":
        svc.check_in(reservation["id"], on_date="2027-03-10")
    elif setup == "checked_out":
        svc.check_in(reservation["id"], on_date="2027-03-10")
        svc.check_out(reservation["id"], on_date="2027-03-12")
    else:
        svc.mark_no_show(reservation["id"], on_date="2027-03-10")
    with pytest.raises(ConflictError):
        svc.cancel_reservation(reservation["id"], cancel_date="2027-03-01")


def test_no_show_first_night_fee(hotel):
    svc = hotel["svc"]
    reservation = book(hotel, deposit="30.00")
    result = svc.mark_no_show(reservation["id"], on_date="2027-03-10")
    assert result["status"] == "no_show"
    assert result["cancellation_fee_cents"] == 10000
    folio = svc.folio(reservation["id"])
    assert [(c["kind"], c["amount_cents"]) for c in folio["charges"]] == [
        ("cancellation_fee", 10000)]
    assert folio["balance_cents"] == 10000 - 3000


def test_no_show_only_from_reserved(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    svc.check_in(reservation["id"], on_date="2027-03-10")
    with pytest.raises(ConflictError):
        svc.mark_no_show(reservation["id"], on_date="2027-03-10")


# ----------------------------------------------------------------------
# Check-in / check-out
# ----------------------------------------------------------------------

def test_check_in_out_flow_and_housekeeping(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    checked = svc.check_in(reservation["id"], on_date="2027-03-10")
    assert checked["status"] == "checked_in"
    assert svc.get_room(hotel["r101"]["id"])["status"] == "clean"  # unchanged
    out = svc.check_out(reservation["id"], on_date="2027-03-12")
    assert out["status"] == "checked_out"
    assert svc.get_room(hotel["r101"]["id"])["status"] == "dirty"
    tasks = svc.list_housekeeping(status="pending")
    assert len(tasks) == 1
    assert tasks[0]["room_id"] == hotel["r101"]["id"]
    assert tasks[0]["reservation_id"] == reservation["id"]
    assert tasks[0]["task_date"] == "2027-03-12"


def test_check_in_out_state_guards(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    with pytest.raises(ConflictError):
        svc.check_out(reservation["id"])       # not checked in yet
    svc.check_in(reservation["id"], on_date="2027-03-10")
    with pytest.raises(ConflictError):
        svc.check_in(reservation["id"], on_date="2027-03-10")  # already in
    svc.check_out(reservation["id"], on_date="2027-03-12")
    with pytest.raises(ConflictError):
        svc.check_in(reservation["id"])
    with pytest.raises(NotFoundError):
        svc.check_in(999)


def test_check_in_out_of_order_room_blocked(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    svc.set_room_status(hotel["r101"]["id"], "out_of_order")
    with pytest.raises(ConflictError):
        svc.check_in(reservation["id"])


def test_checked_out_room_can_be_rebooked(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    svc.check_in(reservation["id"], on_date="2027-03-10")
    svc.check_out(reservation["id"], on_date="2027-03-11")  # early departure
    again = book(hotel, guest="bob", check_in="2027-03-11", check_out="2027-03-13")
    assert again["status"] == "reserved"


# ----------------------------------------------------------------------
# Folio: charges, payments, voids
# ----------------------------------------------------------------------

def test_folio_math_with_extras_and_payments(hotel):
    svc = hotel["svc"]
    reservation = book(hotel, deposit="50.00")       # 20000 room + 2000 tax
    svc.add_charge(reservation["id"], "breakfast", "15.00",
                   description="Breakfast", charge_date="2027-03-11")
    svc.add_charge(reservation["id"], "minibar", "7.50")
    svc.add_charge(reservation["id"], "other", "-2.50",
                   description="Goodwill adjustment")
    svc.add_payment(reservation["id"], "100.00", method="card",
                    paid_date="2027-03-11", reference="txn-1")
    folio = svc.folio(reservation["id"])
    assert folio["charges_total_cents"] == 22000 + 1500 + 750 - 250
    assert folio["payments_total_cents"] == 5000 + 10000
    assert folio["balance_cents"] == 24000 - 15000
    assert folio["reservation"]["id"] == reservation["id"]


def test_add_charge_validation(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    with pytest.raises(ValidationError):
        svc.add_charge(reservation["id"], "breakfast", "0.00")
    with pytest.raises(ValidationError):
        svc.add_charge(reservation["id"], "spa", "10.00")
    with pytest.raises(NotFoundError):
        svc.add_charge(999, "breakfast", "10.00")


def test_add_charge_blocked_on_cancelled_except_fee(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    svc.cancel_reservation(reservation["id"], cancel_date="2027-03-01")
    with pytest.raises(ConflictError):
        svc.add_charge(reservation["id"], "breakfast", "10.00")
    fee = svc.add_charge(reservation["id"], "cancellation_fee", "10.00")
    assert fee["amount_cents"] == 1000


def test_void_charge_and_payment(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    charge = svc.add_charge(reservation["id"], "parking", "12.00")
    payment = svc.add_payment(reservation["id"], "50.00", method="cash")
    assert svc.void_charge(charge["id"])["voided"] == 1
    assert svc.void_payment(payment["id"])["voided"] == 1
    folio = svc.folio(reservation["id"])
    assert folio["charges_total_cents"] == 22000
    assert folio["payments_total_cents"] == 0
    with pytest.raises(ConflictError):
        svc.void_charge(charge["id"])
    with pytest.raises(ConflictError):
        svc.void_payment(payment["id"])
    with pytest.raises(NotFoundError):
        svc.void_charge(999)


def test_add_payment_validation(hotel):
    svc = hotel["svc"]
    reservation = book(hotel)
    with pytest.raises(ValidationError):
        svc.add_payment(reservation["id"], "0.00")
    with pytest.raises(ValidationError):
        svc.add_payment(reservation["id"], "-5.00")
    with pytest.raises(ValidationError):
        svc.add_payment(reservation["id"], "5.00", method="barter")
    ok = svc.add_payment(reservation["id"], "5.00", method="transfer")
    assert ok["amount_cents"] == 500


def test_folio_unknown_reservation(hotel):
    with pytest.raises(NotFoundError):
        hotel["svc"].folio(999)


# ----------------------------------------------------------------------
# Housekeeping and maintenance
# ----------------------------------------------------------------------

def test_housekeeping_lifecycle_cleans_room(hotel):
    svc = hotel["svc"]
    svc.set_room_status(hotel["r101"]["id"], "dirty")
    task = svc.add_housekeeping(hotel["r101"]["id"], "2027-03-12",
                                assignee="Sam Cleaner")
    assert task["status"] == "pending"
    assert svc.set_housekeeping_status(task["id"], "in_progress")["status"] == "in_progress"
    assert svc.get_room(hotel["r101"]["id"])["status"] == "dirty"
    svc.set_housekeeping_status(task["id"], "done")
    assert svc.get_room(hotel["r101"]["id"])["status"] == "clean"
    assert svc.list_housekeeping(status="done", task_date="2027-03-12")
    assert svc.list_housekeeping(task_date="2027-03-13") == []


def test_housekeeping_done_keeps_out_of_order_room(hotel):
    svc = hotel["svc"]
    svc.set_room_status(hotel["r101"]["id"], "out_of_order")
    task = svc.add_housekeeping(hotel["r101"]["id"], "2027-03-12")
    svc.set_housekeeping_status(task["id"], "done")
    assert svc.get_room(hotel["r101"]["id"])["status"] == "out_of_order"
    with pytest.raises(ValidationError):
        svc.set_housekeeping_status(task["id"], "finished")
    with pytest.raises(NotFoundError):
        svc.add_housekeeping(999, "2027-03-12")


def test_maintenance_lifecycle(hotel):
    svc = hotel["svc"]
    ticket = svc.add_maintenance(hotel["r102"]["id"], "Dripping faucet",
                                 priority="high", reported_date="2027-03-10")
    assert ticket["status"] == "open"
    assert ticket["resolved_date"] == ""
    svc.set_maintenance_status(ticket["id"], "in_progress")
    resolved = svc.set_maintenance_status(ticket["id"], "resolved",
                                          on_date="2027-03-11")
    assert resolved["resolved_date"] == "2027-03-11"
    reopened = svc.set_maintenance_status(ticket["id"], "open")
    assert reopened["resolved_date"] == ""
    assert [t["id"] for t in svc.list_maintenance(status="open")] == [ticket["id"]]
    with pytest.raises(ValidationError):
        svc.add_maintenance(hotel["r102"]["id"], "X", priority="whenever")
    with pytest.raises(NotFoundError):
        svc.set_maintenance_status(999, "resolved")


# ----------------------------------------------------------------------
# Demo seed
# ----------------------------------------------------------------------

def test_seed_demo_counts_and_content(svc):
    counts = svc.seed_demo()
    assert counts == {
        "room_types": 3,
        "rooms": 8,
        "rate_rules": 1,
        "guests": 5,
        "reservations": 3,
        "housekeeping_tasks": 1,
        "maintenance_tickets": 1,
    }
    statuses = sorted(r["status"] for r in svc.list_reservations())
    assert statuses == ["checked_in", "checked_out", "reserved"]
    today = date.today()
    staying = svc.list_reservations(status="checked_in")[0]
    assert staying["check_in"] <= today.isoformat() < staying["check_out"]
    future = svc.list_reservations(status="reserved")[0]
    assert future["check_in"] > today.isoformat()
    assert future["deposit_cents"] > 0
    past = svc.list_reservations(status="checked_out")[0]
    assert past["check_out"] < today.isoformat()
    assert svc.folio(past["id"])["balance_cents"] == 0  # fully paid
    assert len(svc.list_housekeeping(status="pending")) == 1
    assert len(svc.list_maintenance(status="open")) == 1
    # High-season rule covers the future family booking.
    future_room = svc.get_room(future["room_id"])
    assert svc.nightly_rate_cents(future_room["room_type_id"],
                                  future["check_in"]) == 26000


def test_seed_demo_twice_conflicts(svc):
    svc.seed_demo()
    with pytest.raises(ConflictError):
        svc.seed_demo()


def test_seed_demo_on_nonempty_db_conflicts(hotel):
    with pytest.raises(ConflictError):
        hotel["svc"].seed_demo()


def test_relative_dates_helper_sanity():
    # Guards the demo test's own date arithmetic assumptions.
    assert (date.today() + timedelta(days=7)) > date.today()
