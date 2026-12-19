"""Business services for VetDesk Pro.

Every public function takes a :class:`vetdesk.store.Store` as its first
argument, validates input through :mod:`vetdesk.domain`, and raises
``NotFoundError`` / ``ValidationError`` / ``ConflictError`` with clear
English messages. Mutations are recorded with ``store.log_event`` and
multi-step writes run inside ``store.transaction()`` so conflict checks
(such as appointment double-booking) are race-safe.

Money is always integer cents. Dates are ``YYYY-MM-DD`` strings and
datetimes are ``YYYY-MM-DDTHH:MM`` strings.
"""

import sqlite3
from datetime import date, datetime, timedelta

from vetdesk import domain
from vetdesk.errors import ConflictError, NotFoundError, ValidationError

PET_STATUSES = ("active", "deceased", "archived")
MAX_APPOINTMENT_MINUTES = 8 * 60

_OWNER_FIELDS = ("name", "phone", "email", "address", "notes", "archived")
_PET_FIELDS = (
    "owner_id", "name", "species", "breed", "sex", "birth_date",
    "weight_kg", "microchip", "allergies", "notes", "status",
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _require(store, table, record_id, label):
    """Return the record or raise NotFoundError (validating the id first)."""
    record_id = domain.validate_positive_int(record_id, f"{label}_id")
    record = store.get(table, record_id)
    if record is None:
        raise NotFoundError(f"{label.capitalize()} {record_id} was not found.")
    return record


def _optional_text(value, field, max_len=domain.MAX_TEXT):
    return domain.validate_text(value, field, required=False, max_len=max_len)


def _validate_bool(value, field):
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    raise ValidationError(f"{field} must be true or false.")


def _validate_non_negative_int(value, field, max_value=10**9):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number.")
    if value < 0:
        raise ValidationError(f"{field} must not be negative.")
    if value > max_value:
        raise ValidationError(f"{field} must be at most {max_value}.")
    return value


def _validate_optional_date(value, field):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return domain.validate_date(value, field)


def _validate_optional_weight(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return domain.validate_weight_kg(value)


def _check_microchip_unique(store, microchip, exclude_pet_id=None):
    if not microchip:
        return
    for pet in store.list_pets():
        if pet["id"] == exclude_pet_id:
            continue
        if pet.get("status") == "archived":
            continue
        if (pet.get("microchip") or "") == microchip:
            raise ConflictError(
                f"Microchip {microchip} is already registered to another pet."
            )


def _validate_appointment_window(starts_at, ends_at):
    starts = domain.validate_datetime(starts_at, "starts_at")
    ends = domain.validate_datetime(ends_at, "ends_at")
    start_dt = datetime.strptime(starts, "%Y-%m-%dT%H:%M")
    end_dt = datetime.strptime(ends, "%Y-%m-%dT%H:%M")
    if end_dt <= start_dt:
        raise ValidationError("ends_at must be after starts_at.")
    if (end_dt - start_dt) > timedelta(minutes=MAX_APPOINTMENT_MINUTES):
        raise ValidationError("An appointment may last at most 8 hours.")
    return starts, ends


def _check_no_conflict(store, vet_id, starts, ends, exclude_id=None):
    conflicts = store.conflicting_appointments(
        vet_id, starts, ends, exclude_id=exclude_id
    )
    if conflicts:
        first = conflicts[0]
        raise ConflictError(
            "The selected staff member already has an appointment "
            f"from {first['starts_at']} to {first['ends_at']}."
        )


def _total_cents(qty, unit_price_cents):
    total = qty * unit_price_cents
    if total > domain.MAX_CENTS:
        raise ValidationError("The charge total is out of the allowed range.")
    return total


# ---------------------------------------------------------------------------
# Owners
# ---------------------------------------------------------------------------

def add_owner(store, name, phone="", email="", address="", notes="",
              archived=False):
    """Create an owner and return the stored record.

    ``archived=True`` is used by CSV import/restore so an exported
    archived owner round-trips as archived.
    """
    fields = {
        "name": domain.validate_text(name, "name"),
        "phone": _optional_text(phone, "phone", max_len=50),
        "email": _optional_text(email, "email", max_len=254),
        "address": _optional_text(address, "address"),
        "notes": _optional_text(notes, "notes", max_len=domain.MAX_NOTES),
        "archived": _validate_bool(archived, "archived"),
    }
    owner_id = store.insert("owners", **fields)
    store.log_event("owner", owner_id, "created", fields["name"])
    return store.get("owners", owner_id)


def update_owner(store, owner_id, **fields):
    """Update whitelisted owner fields; unknown fields are rejected."""
    owner = _require(store, "owners", owner_id, "owner")
    unknown = sorted(set(fields) - set(_OWNER_FIELDS))
    if unknown:
        raise ValidationError(
            f"Unknown owner field(s): {', '.join(unknown)}."
        )
    if not fields:
        return owner
    cleaned = {}
    for field, value in fields.items():
        if field == "name":
            cleaned[field] = domain.validate_text(value, "name")
        elif field == "archived":
            cleaned[field] = _validate_bool(value, "archived")
        elif field == "notes":
            cleaned[field] = _optional_text(value, field, max_len=domain.MAX_NOTES)
        elif field == "phone":
            cleaned[field] = _optional_text(value, field, max_len=50)
        elif field == "email":
            cleaned[field] = _optional_text(value, field, max_len=254)
        else:
            cleaned[field] = _optional_text(value, field)
    store.update("owners", owner["id"], **cleaned)
    store.log_event(
        "owner", owner["id"], "updated", ", ".join(sorted(cleaned))
    )
    return store.get("owners", owner["id"])


def archive_owner(store, owner_id):
    """Archive an owner. Their pets are kept unchanged."""
    owner = _require(store, "owners", owner_id, "owner")
    if not owner.get("archived"):
        store.update("owners", owner["id"], archived=1)
        store.log_event("owner", owner["id"], "archived", owner.get("name", ""))
    return store.get("owners", owner["id"])


# ---------------------------------------------------------------------------
# Pets
# ---------------------------------------------------------------------------

def _clean_pet_fields(store, fields, exclude_pet_id=None,
                      check_microchip=True):
    cleaned = {}
    for field, value in fields.items():
        if field == "owner_id":
            owner = _require(store, "owners", value, "owner")
            if owner.get("archived"):
                raise ConflictError("Cannot assign a pet to an archived owner.")
            cleaned[field] = owner["id"]
        elif field == "name":
            cleaned[field] = domain.validate_text(value, "name")
        elif field == "species":
            cleaned[field] = domain.validate_choice(value, "species", domain.SPECIES)
        elif field == "sex":
            cleaned[field] = domain.validate_choice(value, "sex", domain.SEXES)
        elif field == "status":
            cleaned[field] = domain.validate_choice(value, "status", PET_STATUSES)
        elif field == "birth_date":
            cleaned[field] = _validate_optional_date(value, "birth_date")
            if cleaned[field] is not None \
                    and cleaned[field] > date.today().isoformat():
                raise ValidationError("birth_date must not be in the future.")
        elif field == "weight_kg":
            cleaned[field] = _validate_optional_weight(value)
        elif field == "microchip":
            cleaned[field] = _optional_text(value, field, max_len=100)
        elif field in ("allergies", "notes"):
            cleaned[field] = _optional_text(value, field, max_len=domain.MAX_NOTES)
        else:  # breed
            cleaned[field] = _optional_text(value, field)
    if check_microchip and "microchip" in cleaned:
        _check_microchip_unique(store, cleaned["microchip"], exclude_pet_id)
    return cleaned


def add_pet(store, owner_id, name, species, breed="", sex="unknown",
            birth_date=None, weight_kg=None, microchip="", allergies="",
            notes="", status="active", allow_archived_owner=False):
    """Create a pet for an existing, non-archived owner.

    ``status`` and ``allow_archived_owner`` exist for CSV
    import/restore, so exported pets (including deceased/archived
    pets of archived owners) round-trip faithfully. The microchip
    uniqueness check and the insert run in one transaction (backed
    by a partial unique index), so concurrent inserts of the same
    microchip cannot both succeed.
    """
    clean_status = domain.validate_choice(status, "status", PET_STATUSES)
    with store.transaction():
        owner = _require(store, "owners", owner_id, "owner")
        if owner.get("archived") and not allow_archived_owner:
            raise ConflictError("Cannot add a pet to an archived owner.")
        fields = _clean_pet_fields(store, {
            "name": name, "species": species, "breed": breed, "sex": sex,
            "birth_date": birth_date, "weight_kg": weight_kg,
            "microchip": microchip, "allergies": allergies, "notes": notes,
        }, check_microchip=(clean_status != "archived"))
        fields["owner_id"] = owner["id"]
        fields["status"] = clean_status
        try:
            pet_id = store.insert("pets", **fields)
        except sqlite3.IntegrityError:
            raise ConflictError(
                f"Microchip {fields['microchip']} is already registered "
                "to another pet."
            ) from None
        store.log_event("pet", pet_id, "created", fields["name"])
    return store.get("pets", pet_id)


def update_pet(store, pet_id, **fields):
    """Update whitelisted pet fields (including status).

    The record is re-read and the microchip uniqueness check runs
    inside the same transaction as the update, so concurrent updates
    cannot both claim one microchip.
    """
    unknown = sorted(set(fields) - set(_PET_FIELDS))
    if unknown:
        raise ValidationError(f"Unknown pet field(s): {', '.join(unknown)}.")
    pet_id = domain.validate_positive_int(pet_id, "pet_id")
    if not fields:
        return _require(store, "pets", pet_id, "pet")
    with store.transaction():
        pet = _require(store, "pets", pet_id, "pet")
        final_status = fields.get("status", pet.get("status"))
        cleaned = _clean_pet_fields(
            store, fields, exclude_pet_id=pet["id"],
            check_microchip=(final_status != "archived"),
        )
        # Reactivating an archived pet must not resurrect a duplicate
        # microchip.
        if cleaned.get("status") not in (None, "archived") \
                and pet.get("status") == "archived" \
                and "microchip" not in cleaned:
            _check_microchip_unique(
                store, pet.get("microchip") or "", exclude_pet_id=pet["id"]
            )
        try:
            store.update("pets", pet["id"], **cleaned)
        except sqlite3.IntegrityError:
            raise ConflictError(
                "Microchip is already registered to another pet."
            ) from None
        store.log_event(
            "pet", pet["id"], "updated", ", ".join(sorted(cleaned)))
    return store.get("pets", pet_id)


def set_pet_status(store, pet_id, status):
    """Set a pet's status to active, deceased, or archived."""
    return update_pet(store, pet_id, status=status)


# ---------------------------------------------------------------------------
# Staff
# ---------------------------------------------------------------------------

def add_staff(store, name, role, phone="", email=""):
    """Create an active staff member."""
    fields = {
        "name": domain.validate_text(name, "name"),
        "role": domain.validate_choice(role, "role", domain.ROLES),
        "phone": _optional_text(phone, "phone", max_len=50),
        "email": _optional_text(email, "email", max_len=254),
        "active": 1,
    }
    staff_id = store.insert("staff", **fields)
    store.log_event("staff", staff_id, "created", fields["name"])
    return store.get("staff", staff_id)


def set_staff_active(store, staff_id, active):
    """Activate or deactivate a staff member."""
    member = _require(store, "staff", staff_id, "staff")
    value = _validate_bool(active, "active")
    if member.get("active") != value:
        store.update("staff", member["id"], active=value)
        store.log_event(
            "staff", member["id"],
            "activated" if value else "deactivated", member.get("name", ""),
        )
    return store.get("staff", member["id"])


def _require_bookable_staff(store, vet_id):
    member = _require(store, "staff", vet_id, "staff")
    if not member.get("active"):
        raise ConflictError("The selected staff member is not active.")
    if member.get("role") not in ("vet", "nurse"):
        raise ValidationError(
            "Appointments can only be booked with a vet or a nurse."
        )
    return member


# ---------------------------------------------------------------------------
# Appointments
# ---------------------------------------------------------------------------

def book_appointment(store, pet_id, vet_id, starts_at, ends_at,
                     reason="", notes=""):
    """Book an appointment, rejecting overlaps for the same staff member.

    Touching endpoints (one appointment ending exactly when the next
    starts) are allowed. The conflict check and insert run in one
    transaction so concurrent bookings cannot double-book a slot.
    """
    pet_id = domain.validate_positive_int(pet_id, "pet_id")
    vet_id = domain.validate_positive_int(vet_id, "vet_id")
    starts, ends = _validate_appointment_window(starts_at, ends_at)
    clean_reason = _optional_text(reason, "reason")
    clean_notes = _optional_text(notes, "notes", max_len=domain.MAX_NOTES)
    with store.transaction():
        # Re-read pet/staff inside the transaction so a concurrent
        # status change cannot slip past these checks.
        pet = _require(store, "pets", pet_id, "pet")
        if pet.get("status") != "active":
            raise ConflictError(
                f"Cannot book an appointment for a pet with status "
                f"'{pet.get('status')}'."
            )
        member = _require_bookable_staff(store, vet_id)
        fields = {
            "pet_id": pet["id"],
            "vet_id": member["id"],
            "starts_at": starts,
            "ends_at": ends,
            "reason": clean_reason,
            "status": "scheduled",
            "notes": clean_notes,
        }
        _check_no_conflict(store, member["id"], starts, ends)
        appointment_id = store.insert("appointments", **fields)
        store.log_event(
            "appointment", appointment_id, "booked",
            f"pet {pet['id']} with staff {member['id']} at {starts}",
        )
    return store.get("appointments", appointment_id)


def reschedule_appointment(store, appointment_id, starts_at, ends_at):
    """Move a scheduled or checked-in appointment to a new time slot."""
    appointment_id = domain.validate_positive_int(
        appointment_id, "appointment_id")
    starts, ends = _validate_appointment_window(starts_at, ends_at)
    with store.transaction():
        appointment = _require(
            store, "appointments", appointment_id, "appointment")
        if appointment.get("status") not in ("scheduled", "checked_in"):
            raise ConflictError(
                f"A '{appointment.get('status')}' appointment cannot be "
                "rescheduled."
            )
        _check_no_conflict(
            store, appointment["vet_id"], starts, ends,
            exclude_id=appointment["id"],
        )
        store.update(
            "appointments", appointment["id"],
            starts_at=starts, ends_at=ends,
        )
        store.log_event(
            "appointment", appointment["id"], "rescheduled",
            f"{appointment['starts_at']} -> {starts}",
        )
    return store.get("appointments", appointment_id)


def set_appointment_status(store, appointment_id, status):
    """Transition an appointment, enforcing the allowed-transition map."""
    target = domain.validate_choice(
        status, "status", domain.APPOINTMENT_STATUSES
    )
    appointment_id = domain.validate_positive_int(
        appointment_id, "appointment_id")
    with store.transaction():
        appointment = _require(
            store, "appointments", appointment_id, "appointment")
        current = appointment.get("status")
        if not domain.can_transition(current, target):
            raise ConflictError(
                f"An appointment cannot move from '{current}' to '{target}'."
            )
        store.update("appointments", appointment["id"], status=target)
        store.log_event(
            "appointment", appointment["id"], "status_changed",
            f"{current} -> {target}",
        )
    return store.get("appointments", appointment_id)


def cancel_appointment(store, appointment_id):
    """Cancel an appointment (subject to the transition rules)."""
    return set_appointment_status(store, appointment_id, "cancelled")


def _require_active_pet(store, pet_id, action):
    pet = _require(store, "pets", pet_id, "pet")
    if pet.get("status") != "active":
        raise ConflictError(
            f"Cannot {action} for a pet with status '{pet.get('status')}'."
        )
    return pet


# ---------------------------------------------------------------------------
# Visits and vaccinations
# ---------------------------------------------------------------------------

def record_visit(store, pet_id, visit_date, diagnosis="", treatment="",
                 vet_id=None, appointment_id=None, weight_kg=None, notes=""):
    """Record a clinical visit; a supplied weight also updates the pet.

    Deceased/archived pets are rejected (charges and payments for
    them remain allowed, so outstanding balances can still settle).
    """
    pet = _require_active_pet(store, pet_id, "record a visit")
    vet = _require(store, "staff", vet_id, "staff") if vet_id is not None else None
    appointment = None
    if appointment_id is not None:
        appointment = _require(store, "appointments", appointment_id, "appointment")
        if appointment["pet_id"] != pet["id"]:
            raise ValidationError(
                "The appointment belongs to a different pet."
            )
    weight = _validate_optional_weight(weight_kg)
    fields = {
        "pet_id": pet["id"],
        "vet_id": vet["id"] if vet else None,
        "appointment_id": appointment["id"] if appointment else None,
        "visit_date": domain.validate_date(visit_date, "visit_date"),
        "diagnosis": _optional_text(diagnosis, "diagnosis", max_len=domain.MAX_NOTES),
        "treatment": _optional_text(treatment, "treatment", max_len=domain.MAX_NOTES),
        "weight_kg": weight,
        "notes": _optional_text(notes, "notes", max_len=domain.MAX_NOTES),
    }
    with store.transaction():
        _require_active_pet(store, pet["id"], "record a visit")
        visit_id = store.insert("visits", **fields)
        if weight is not None:
            store.update("pets", pet["id"], weight_kg=weight)
        store.log_event(
            "visit", visit_id, "recorded",
            f"pet {pet['id']} on {fields['visit_date']}",
        )
    return store.get("visits", visit_id)


def record_vaccination(store, pet_id, vaccine_type, given_date,
                       validity_months=None, batch="", vet_id=None, notes=""):
    """Record a vaccination, computing its booster due date.

    When ``validity_months`` is omitted, the per-type default from
    ``domain.DEFAULT_VACCINE_VALIDITY_MONTHS`` is used.
    """
    pet = _require_active_pet(store, pet_id, "record a vaccination")
    vaccine = domain.validate_choice(
        vaccine_type, "vaccine_type", domain.VACCINE_TYPES
    )
    given = domain.validate_date(given_date, "given_date")
    if validity_months is None:
        months = domain.DEFAULT_VACCINE_VALIDITY_MONTHS[vaccine]
    else:
        months = domain.validate_positive_int(validity_months, "validity_months")
        if months > 120:
            raise ValidationError("validity_months must be at most 120.")
    vet = _require(store, "staff", vet_id, "staff") if vet_id is not None else None
    fields = {
        "pet_id": pet["id"],
        "vaccine_type": vaccine,
        "given_date": given,
        "due_date": domain.add_months(given, months),
        "batch": _optional_text(batch, "batch", max_len=100),
        "vet_id": vet["id"] if vet else None,
        "notes": _optional_text(notes, "notes", max_len=domain.MAX_NOTES),
    }
    with store.transaction():
        _require_active_pet(store, pet["id"], "record a vaccination")
        vaccination_id = store.insert("vaccinations", **fields)
        store.log_event(
            "vaccination", vaccination_id, "recorded",
            f"{vaccine} for pet {pet['id']}, due {fields['due_date']}",
        )
    return store.get("vaccinations", vaccination_id)


# ---------------------------------------------------------------------------
# Supplies
# ---------------------------------------------------------------------------

def add_supply(store, name, unit="unit", stock_qty=0, reorder_level=0,
               unit_price_cents=0):
    """Create a supply item; names are unique (case-insensitively).

    The uniqueness check and insert run in one transaction (backed
    by a NOCASE unique index), so concurrent inserts of the same
    name cannot both succeed.
    """
    clean_name = domain.validate_text(name, "name")
    fields = {
        "name": clean_name,
        "unit": domain.validate_text(unit, "unit", max_len=50),
        "stock_qty": _validate_non_negative_int(stock_qty, "stock_qty"),
        "reorder_level": _validate_non_negative_int(reorder_level, "reorder_level"),
        "unit_price_cents": domain.validate_cents(
            unit_price_cents, "unit_price_cents", allow_zero=True
        ),
    }
    with store.transaction():
        for existing in store.list_supplies():
            if (existing.get("name") or "").strip().casefold() \
                    == clean_name.casefold():
                raise ConflictError(
                    f"A supply named '{clean_name}' already exists.")
        try:
            supply_id = store.insert("supplies", **fields)
        except sqlite3.IntegrityError:
            raise ConflictError(
                f"A supply named '{clean_name}' already exists."
            ) from None
        store.log_event("supply", supply_id, "created", clean_name)
    return store.get("supplies", supply_id)


def adjust_stock(store, supply_id, delta):
    """Adjust stock by ``delta`` (may be negative, never below zero)."""
    supply = _require(store, "supplies", supply_id, "supply")
    if isinstance(delta, bool) or not isinstance(delta, int):
        raise ValidationError("delta must be a whole number.")
    if abs(delta) > 10**9:
        raise ValidationError("delta must be between -1000000000 and "
                              "1000000000.")
    with store.transaction():
        current = store.get("supplies", supply["id"])
        new_qty = current["stock_qty"] + delta
        if new_qty > 10**12:
            raise ValidationError("stock quantity is out of the allowed "
                                  "range.")
        if new_qty < 0:
            raise ConflictError(
                f"Stock of '{current['name']}' cannot go below zero "
                f"(have {current['stock_qty']}, adjustment {delta})."
            )
        store.update("supplies", supply["id"], stock_qty=new_qty)
        store.log_event(
            "supply", supply["id"], "stock_adjusted",
            f"{current['stock_qty']} -> {new_qty}",
        )
    return store.get("supplies", supply["id"])


def use_supply(store, supply_id, qty, pet_id=None, charge=False,
               charge_date=None):
    """Consume stock, optionally charging a pet at the unit price.

    Returns the updated supply record plus ``charge_id`` (or ``None``)
    and ``charged_cents``. Stock can never go negative.
    """
    supply = _require(store, "supplies", supply_id, "supply")
    qty = domain.validate_positive_int(qty, "qty")
    if not isinstance(charge, bool):
        raise ValidationError("charge must be true or false.")
    pet = None
    if pet_id is not None:
        pet = _require(store, "pets", pet_id, "pet")
    if charge and pet is None:
        raise ValidationError("A pet is required when charging for a supply.")
    clean_charge_date = None
    if charge:
        clean_charge_date = domain.validate_date(
            charge_date if charge_date is not None else date.today().isoformat(),
            "charge_date",
        )
    charge_id = None
    charged_cents = 0
    with store.transaction():
        current = store.get("supplies", supply["id"])
        if qty > current["stock_qty"]:
            raise ConflictError(
                f"Not enough stock of '{current['name']}': "
                f"have {current['stock_qty']}, requested {qty}."
            )
        store.update(
            "supplies", supply["id"],
            stock_qty=current["stock_qty"] - qty,
        )
        store.log_event(
            "supply", supply["id"], "used",
            f"{qty} {current.get('unit', 'unit')} of {current['name']}",
        )
        if charge:
            charged_cents = _total_cents(qty, current["unit_price_cents"])
            charge_id = store.insert(
                "charges",
                pet_id=pet["id"], visit_id=None,
                description=f"Supply: {current['name']}",
                qty=qty, unit_price_cents=current["unit_price_cents"],
                total_cents=charged_cents, charge_date=clean_charge_date,
                voided=0,
            )
            store.log_event(
                "charge", charge_id, "created",
                f"Supply: {current['name']} x{qty} for pet {pet['id']}",
            )
    result = store.get("supplies", supply["id"])
    result["charge_id"] = charge_id
    result["charged_cents"] = charged_cents
    return result


# ---------------------------------------------------------------------------
# Charges and payments
# ---------------------------------------------------------------------------

def add_charge(store, pet_id, description, qty, unit_price_cents,
               charge_date, visit_id=None):
    """Add a charge to a pet's account; total is qty x unit price."""
    pet = _require(store, "pets", pet_id, "pet")
    visit = None
    if visit_id is not None:
        visit = _require(store, "visits", visit_id, "visit")
        if visit["pet_id"] != pet["id"]:
            raise ValidationError("The visit belongs to a different pet.")
    qty = domain.validate_positive_int(qty, "qty")
    price = domain.validate_cents(
        unit_price_cents, "unit_price_cents", allow_zero=True
    )
    fields = {
        "pet_id": pet["id"],
        "visit_id": visit["id"] if visit else None,
        "description": domain.validate_text(description, "description"),
        "qty": qty,
        "unit_price_cents": price,
        "total_cents": _total_cents(qty, price),
        "charge_date": domain.validate_date(charge_date, "charge_date"),
        "voided": 0,
    }
    charge_id = store.insert("charges", **fields)
    store.log_event(
        "charge", charge_id, "created",
        f"{fields['description']} for pet {pet['id']}",
    )
    return store.get("charges", charge_id)


def void_charge(store, charge_id):
    """Void a charge so it no longer counts toward the pet's balance."""
    charge_id = domain.validate_positive_int(charge_id, "charge_id")
    with store.transaction():
        charge = _require(store, "charges", charge_id, "charge")
        if charge.get("voided"):
            raise ConflictError("This charge has already been voided.")
        store.update("charges", charge["id"], voided=1)
        store.log_event(
            "charge", charge["id"], "voided", charge.get("description", ""))
    return store.get("charges", charge_id)


def record_payment(store, pet_id, amount_cents, method, paid_date, note=""):
    """Record a payment. Overpayment is allowed and becomes credit."""
    pet = _require(store, "pets", pet_id, "pet")
    fields = {
        "pet_id": pet["id"],
        "amount_cents": domain.validate_cents(amount_cents, "amount_cents"),
        "method": domain.validate_choice(method, "method", domain.PAYMENT_METHODS),
        "paid_date": domain.validate_date(paid_date, "paid_date"),
        "note": _optional_text(note, "note", max_len=domain.MAX_NOTES),
    }
    payment_id = store.insert("payments", **fields)
    store.log_event(
        "payment", payment_id, "recorded",
        f"{fields['amount_cents']} cents for pet {pet['id']}",
    )
    return store.get("payments", payment_id)


# ---------------------------------------------------------------------------
# Pet detail
# ---------------------------------------------------------------------------

def pet_detail(store, pet_id):
    """Return everything known about one pet, including its balance."""
    pet = _require(store, "pets", pet_id, "pet")
    owner = store.get("owners", pet["owner_id"])
    age = None
    if pet.get("birth_date"):
        try:
            age = domain.age_years(pet["birth_date"], date.today().isoformat())
        except ValidationError:
            age = None
    return {
        "pet": pet,
        "owner": owner,
        "appointments": store.list_appointments(pet_id=pet["id"]),
        "visits": store.list_visits(pet_id=pet["id"]),
        "vaccinations": store.list_vaccinations(pet_id=pet["id"]),
        "charges": store.list_charges(pet_id=pet["id"], include_voided=True),
        "payments": store.list_payments(pet_id=pet["id"]),
        "balance_cents": store.pet_balance_cents(pet["id"]),
        "age_years": age,
    }


# ---------------------------------------------------------------------------
# Demo seed data (clearly fictional)
# ---------------------------------------------------------------------------

def seed_demo(store, base_date=None):
    """Seed realistic, clearly fictional demo data and return counts.

    Raises ConflictError when owners already exist, so it can never
    silently duplicate demo data into a clinic's real database.
    The whole seed runs in one transaction: either all demo data is
    written or none of it is.
    """
    with store.transaction():
        return _seed_demo(store, base_date=base_date)


def _seed_demo(store, base_date=None):
    if store.list_owners(include_archived=True):
        raise ConflictError(
            "Demo data can only be seeded into an empty database."
        )
    base = date.fromisoformat(
        domain.validate_date(
            base_date if base_date is not None else date.today().isoformat(),
            "base_date",
        )
    )

    def day(offset):
        try:
            return (base + timedelta(days=offset)).isoformat()
        except OverflowError:
            raise ValidationError(
                "base_date is out of the allowed range.") from None

    def at(offset, time):
        return f"{day(offset)}T{time}"

    vet_one = add_staff(store, "Demo Vet One", "vet",
                        phone="000-000-0001", email="vet.one@example.invalid")
    vet_two = add_staff(store, "Demo Vet Two", "vet",
                        phone="000-000-0002", email="vet.two@example.invalid")
    nurse = add_staff(store, "Demo Nurse One", "nurse",
                      phone="000-000-0003", email="nurse.one@example.invalid")
    receptionist = add_staff(store, "Demo Reception One", "receptionist",
                             phone="000-000-0004",
                             email="reception.one@example.invalid")

    owner_one = add_owner(store, "Demo Owner One", phone="000-000-0101",
                          email="owner.one@example.invalid",
                          address="1 Example Street")
    owner_two = add_owner(store, "Demo Owner Two", phone="000-000-0102",
                          email="owner.two@example.invalid",
                          address="2 Example Street")
    owner_three = add_owner(store, "Demo Owner Three", phone="000-000-0103",
                            email="owner.three@example.invalid",
                            address="3 Example Street")

    pet_alpha = add_pet(store, owner_one["id"], "Demo Pet Alpha", "dog",
                        breed="Example Breed", sex="male",
                        birth_date=day(-365 * 4), weight_kg=18.5,
                        microchip="DEMO-CHIP-001")
    pet_beta = add_pet(store, owner_one["id"], "Demo Pet Beta", "cat",
                       breed="Example Breed", sex="female",
                       birth_date=day(-365 * 2), weight_kg=4.2,
                       microchip="DEMO-CHIP-002")
    pet_gamma = add_pet(store, owner_two["id"], "Demo Pet Gamma", "dog",
                        breed="Example Breed", sex="female",
                        birth_date=day(-365 * 6), weight_kg=25.0,
                        microchip="DEMO-CHIP-003", allergies="Example allergy")
    pet_delta = add_pet(store, owner_three["id"], "Demo Pet Delta", "rabbit",
                        sex="unknown", birth_date=day(-365), weight_kg=1.8)

    appointments = []
    past = book_appointment(store, pet_alpha["id"], vet_one["id"],
                            at(-7, "09:00"), at(-7, "09:30"),
                            reason="Annual checkup")
    set_appointment_status(store, past["id"], "checked_in")
    set_appointment_status(store, past["id"], "in_progress")
    set_appointment_status(store, past["id"], "completed")
    appointments.append(past)

    missed = book_appointment(store, pet_gamma["id"], vet_two["id"],
                              at(-3, "10:00"), at(-3, "10:30"),
                              reason="Dental review")
    set_appointment_status(store, missed["id"], "no_show")
    appointments.append(missed)

    appointments.append(book_appointment(
        store, pet_beta["id"], vet_one["id"], at(0, "09:00"), at(0, "09:30"),
        reason="Vaccination booster"))
    appointments.append(book_appointment(
        store, pet_alpha["id"], vet_one["id"], at(2, "11:00"), at(2, "11:30"),
        reason="Follow-up"))
    appointments.append(book_appointment(
        store, pet_delta["id"], nurse["id"], at(5, "14:00"), at(5, "14:30"),
        reason="Weight check"))
    appointments.append(book_appointment(
        store, pet_gamma["id"], vet_two["id"], at(10, "12:00"), at(10, "12:45"),
        reason="Dental review"))

    visits = [record_visit(
        store, pet_alpha["id"], day(-7), diagnosis="Healthy",
        treatment="Routine examination", vet_id=vet_one["id"],
        appointment_id=past["id"], weight_kg=18.4)]

    vaccinations = [
        # Overdue: given 13 months ago with 12-month validity.
        record_vaccination(store, pet_alpha["id"], "other",
                           domain.add_months(day(0), -13),
                           validity_months=12, batch="DEMO-BATCH-1",
                           vet_id=vet_one["id"]),
        # Due within 30 days.
        record_vaccination(store, pet_beta["id"], "feline_leukemia",
                           domain.add_months(day(15), -12),
                           batch="DEMO-BATCH-2", vet_id=vet_one["id"]),
        # Current for a long time (rabies default validity).
        record_vaccination(store, pet_gamma["id"], "rabies", day(-30),
                           batch="DEMO-BATCH-3", vet_id=vet_two["id"]),
        record_vaccination(store, pet_alpha["id"], "rabies", day(-60),
                           batch="DEMO-BATCH-4", vet_id=vet_one["id"]),
    ]

    supplies = [
        add_supply(store, "Demo Bandage", unit="roll", stock_qty=40,
                   reorder_level=10, unit_price_cents=350),
        add_supply(store, "Demo Syringe", unit="piece", stock_qty=5,
                   reorder_level=20, unit_price_cents=120),
        add_supply(store, "Demo Examination Gloves", unit="box",
                   stock_qty=12, reorder_level=4, unit_price_cents=900),
    ]

    charges = [
        add_charge(store, pet_alpha["id"], "Annual checkup", 1, 12000,
                   day(-7), visit_id=visits[0]["id"]),
        add_charge(store, pet_alpha["id"], "Blood panel", 1, 8500, day(-7)),
        add_charge(store, pet_beta["id"], "Vaccination booster", 1, 6000,
                   day(-1)),
        add_charge(store, pet_gamma["id"], "Dental review", 1, 9000, day(-3)),
    ]
    payments = [
        # Pet Alpha is left in arrears: 20500 charged, 10000 paid.
        record_payment(store, pet_alpha["id"], 10000, "card", day(-7),
                       note="Partial payment"),
        record_payment(store, pet_beta["id"], 6000, "cash", day(-1)),
        record_payment(store, pet_gamma["id"], 9000, "transfer", day(-3)),
    ]

    counts = {
        "owners": 3,
        "pets": 4,
        "staff": 4,
        "appointments": len(appointments),
        "visits": len(visits),
        "vaccinations": len(vaccinations),
        "supplies": len(supplies),
        "charges": len(charges),
        "payments": len(payments),
    }
    store.log_event("demo", 0, "seeded", f"base_date {base.isoformat()}")
    return counts
