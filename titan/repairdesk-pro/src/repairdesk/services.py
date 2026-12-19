"""Business-rule layer for RepairDesk Pro.

Every public function takes the :class:`~repairdesk.store.Store` as its
first argument and returns plain ``dict`` rows (or lists of them), so the
CLI and the web UI can serialize results directly.

Rules enforced here (see ``docs/SPEC.md``):

- Duplicate guards are case-insensitive: customer email (non-empty),
  part SKU, device serial (non-empty).
- A technician may only be assigned while not archived and below their
  ``max_open_tickets`` capacity of non-terminal tickets.
- Ticket status changes follow ``domain.ALLOWED_TRANSITIONS``; moving
  ``awaiting_approval -> in_repair`` (and ``diagnosing -> in_repair``
  when an estimate exists) requires an approved estimate. Delivering
  stamps ``delivered_on``; cancelling returns used parts to stock
  exactly once and flags the lines ``stock_returned``.
- Parts are stock-checked and decremented atomically inside a store
  transaction; the unit price is snapshotted on the ticket line. The
  same part twice on one ticket merges quantities only when the
  snapshot price still matches the part's current price, otherwise the
  caller must remove the line first (unique ``(ticket_id, part_id)``).
- Warranty tickets are zero-charge: labor and estimate must stay 0 and
  parts are snapshotted at 0 cents, so their balance is always 0.
- Archive guards: a customer, device, or technician with open
  (non-terminal) tickets cannot be archived. A part used on an open
  ticket *can* be archived; existing lines keep their snapshot price
  and stock returns still work.
- Every meaningful mutation appends a ticket event (opened, assigned,
  estimate, estimate_approved, labor, status, part_added, part_removed,
  payment, warranty_claim) as an audit trail.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from . import domain
from .errors import ConflictError, NotFoundError, ValidationError

__all__ = [
    "add_customer",
    "archive_customer",
    "add_technician",
    "archive_technician",
    "add_device",
    "archive_device",
    "add_part",
    "archive_part",
    "restock_part",
    "low_stock",
    "open_ticket",
    "assign_ticket",
    "set_estimate",
    "approve_estimate",
    "set_labor",
    "change_status",
    "add_part_to_ticket",
    "remove_part_from_ticket",
    "record_payment",
    "ticket_total_cents",
    "ticket_paid_cents",
    "ticket_balance_cents",
    "ticket_detail",
    "warranty_claim",
    "seed_demo",
]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _id(value: Any, field: str) -> int:
    return domain.validate_int(
        value, field, min_value=1, max_value=domain.MAX_ID)


def _require(row: dict | None, label: str, record_id: int) -> dict:
    if row is None:
        raise NotFoundError(f"{label} {record_id} not found")
    return row


def _get_customer(store: Any, customer_id: Any) -> dict:
    customer_id = _id(customer_id, "customer_id")
    return _require(store.get_customer(customer_id), "customer", customer_id)


def _get_technician(store: Any, technician_id: Any) -> dict:
    technician_id = _id(technician_id, "technician_id")
    return _require(
        store.get_technician(technician_id), "technician", technician_id
    )


def _get_device(store: Any, device_id: Any) -> dict:
    device_id = _id(device_id, "device_id")
    return _require(store.get_device(device_id), "device", device_id)


def _get_part(store: Any, part_id: Any) -> dict:
    part_id = _id(part_id, "part_id")
    return _require(store.get_part(part_id), "part", part_id)


def _get_ticket(store: Any, ticket_id: Any) -> dict:
    ticket_id = _id(ticket_id, "ticket_id")
    return _require(store.get_ticket(ticket_id), "ticket", ticket_id)


def _is_open(ticket: dict) -> bool:
    return ticket["status"] not in domain.TERMINAL_STATUSES


def _is_warranty(ticket: dict) -> bool:
    return ticket.get("warranty_of_ticket_id") is not None


def _event(store: Any, ticket_id: int, kind: str, detail: str = "") -> None:
    store.add_event(ticket_id, kind, detail[: domain.MAX_DETAIL_LENGTH])


def _open_tickets(store: Any) -> list[dict]:
    return [t for t in store.list_tickets() if _is_open(t)]


def _check_capacity(
    store: Any, technician: dict, exclude_ticket_id: int | None = None
) -> None:
    """Raise ConflictError if the technician is at open-ticket capacity."""
    open_count = sum(
        1
        for t in store.list_tickets(technician_id=technician["id"])
        if _is_open(t) and t["id"] != exclude_ticket_id
    )
    if open_count >= technician["max_open_tickets"]:
        raise ConflictError(
            f"technician {technician['id']} is at capacity "
            f"({open_count}/{technician['max_open_tickets']} open tickets)"
        )


def _check_assignable(
    store: Any, technician: dict, exclude_ticket_id: int | None = None
) -> None:
    if technician["archived"]:
        raise ConflictError(f"technician {technician['id']} is archived")
    _check_capacity(store, technician, exclude_ticket_id)


# ---------------------------------------------------------------------------
# Customers / technicians / devices / parts
# ---------------------------------------------------------------------------

def add_customer(
    store: Any, name: str, email: str = "", phone: str = ""
) -> dict:
    name = domain.clean_text(
        name, "name", required=True, max_length=domain.MAX_NAME_LENGTH
    )
    email = domain.clean_email(email)
    phone = domain.clean_phone(phone)
    with store.transaction():
        if email:
            existing = store.find_customer_by_email(email)
            if existing is not None:
                raise ConflictError(
                    f"a customer with email {email} already exists "
                    f"(id {existing['id']})"
                )
        customer_id = store.add_customer(name, email, phone)
        return _get_customer(store, customer_id)


def archive_customer(store: Any, customer_id: int) -> dict:
    """Archive a customer; refused while they have open tickets."""
    customer_id = _id(customer_id, "customer_id")
    with store.transaction():
        customer = _get_customer(store, customer_id)
        if customer["archived"]:
            return customer
        open_tickets = [
            t for t in store.list_tickets(customer_id=customer["id"])
            if _is_open(t)
        ]
        if open_tickets:
            raise ConflictError(
                f"customer {customer['id']} has {len(open_tickets)} open "
                "ticket(s) and cannot be archived"
            )
        return store.update_customer(customer["id"], archived=1)


def add_technician(
    store: Any,
    name: str,
    specialty: str = "",
    max_open_tickets: int = domain.DEFAULT_MAX_OPEN_TICKETS,
) -> dict:
    name = domain.clean_text(
        name, "name", required=True, max_length=domain.MAX_NAME_LENGTH
    )
    specialty = domain.clean_text(
        specialty, "specialty", max_length=domain.MAX_NAME_LENGTH
    )
    if max_open_tickets is None:
        max_open_tickets = domain.DEFAULT_MAX_OPEN_TICKETS
    max_open_tickets = domain.validate_int(
        max_open_tickets,
        "max_open_tickets",
        min_value=domain.MIN_MAX_OPEN_TICKETS,
        max_value=domain.MAX_MAX_OPEN_TICKETS,
    )
    with store.transaction():
        technician_id = store.add_technician(
            name, specialty, max_open_tickets)
        return _get_technician(store, technician_id)


def archive_technician(store: Any, technician_id: int) -> dict:
    """Archive a technician; refused while they have open tickets."""
    technician_id = _id(technician_id, "technician_id")
    with store.transaction():
        technician = _get_technician(store, technician_id)
        if technician["archived"]:
            return technician
        open_tickets = [
            t
            for t in store.list_tickets(technician_id=technician["id"])
            if _is_open(t)
        ]
        if open_tickets:
            raise ConflictError(
                f"technician {technician['id']} has {len(open_tickets)} "
                "open ticket(s) and cannot be archived"
            )
        return store.update_technician(technician["id"], archived=1)


def add_device(
    store: Any,
    customer_id: int,
    kind: str,
    brand: str = "",
    model: str = "",
    serial: str = "",
) -> dict:
    customer_id = _id(customer_id, "customer_id")
    kind = domain.clean_text(
        kind, "kind", required=True, max_length=domain.MAX_KIND_LENGTH
    )
    brand = domain.clean_text(brand, "brand", max_length=domain.MAX_NAME_LENGTH)
    model = domain.clean_text(model, "model", max_length=domain.MAX_NAME_LENGTH)
    serial = domain.clean_text(
        serial, "serial", max_length=domain.MAX_SERIAL_LENGTH
    )
    with store.transaction():
        customer = _get_customer(store, customer_id)
        if customer["archived"]:
            raise ConflictError(f"customer {customer['id']} is archived")
        if serial:
            other = store.find_device_by_serial(serial)
            if other is not None:
                raise ConflictError(
                    f"a device with serial {serial} already exists "
                    f"(id {other['id']})"
                )
        device_id = store.add_device(
            customer["id"], kind, brand, model, serial)
        return _get_device(store, device_id)


def archive_device(store: Any, device_id: int) -> dict:
    """Archive a device; refused while it has an open ticket."""
    device_id = _id(device_id, "device_id")
    with store.transaction():
        device = _get_device(store, device_id)
        if device["archived"]:
            return device
        open_tickets = [
            t
            for t in store.list_tickets(customer_id=device["customer_id"])
            if t["device_id"] == device["id"] and _is_open(t)
        ]
        if open_tickets:
            raise ConflictError(
                f"device {device['id']} has {len(open_tickets)} open "
                "ticket(s) and cannot be archived"
            )
        return store.update_device(device["id"], archived=1)


def add_part(
    store: Any,
    sku: str,
    name: str,
    unit_price_cents: int,
    stock_qty: int = 0,
    reorder_level: int = 0,
) -> dict:
    sku = domain.clean_text(
        sku, "sku", required=True, max_length=domain.MAX_SKU_LENGTH
    )
    name = domain.clean_text(
        name, "name", required=True, max_length=domain.MAX_NAME_LENGTH
    )
    unit_price_cents = domain.validate_money_cents(
        unit_price_cents, "unit_price_cents"
    )
    stock_qty = domain.validate_int(
        0 if stock_qty is None else stock_qty,
        "stock_qty",
        min_value=0,
        max_value=domain.MAX_STOCK_QTY,
    )
    reorder_level = domain.validate_int(
        0 if reorder_level is None else reorder_level,
        "reorder_level",
        min_value=0,
        max_value=domain.MAX_STOCK_QTY,
    )
    with store.transaction():
        existing = store.find_part_by_sku(sku)
        if existing is not None:
            raise ConflictError(
                f"a part with SKU {sku} already exists (id {existing['id']})"
            )
        part_id = store.add_part(
            sku, name, unit_price_cents, stock_qty, reorder_level
        )
        return _get_part(store, part_id)


def archive_part(store: Any, part_id: int) -> dict:
    """Archive a part.

    Unlike customers/devices/technicians, a part used on an open ticket
    may be archived: existing ticket lines keep their snapshot price,
    and removing a line or cancelling the ticket still returns stock.
    Archived parts simply cannot be added to tickets any more.
    """
    part_id = _id(part_id, "part_id")
    with store.transaction():
        part = _get_part(store, part_id)
        if part["archived"]:
            return part
        return store.update_part(part["id"], archived=1)


def restock_part(store: Any, part_id: int, qty: int) -> dict:
    part_id = _id(part_id, "part_id")
    qty = domain.validate_qty(qty)
    with store.transaction():
        part = _get_part(store, part_id)
        store.adjust_stock(part["id"], qty)
        return _get_part(store, part["id"])


def low_stock(store: Any) -> list[dict]:
    """Non-archived parts at or below their reorder level, worst first."""
    rows = [
        p
        for p in store.list_parts(include_archived=False)
        if p["stock_qty"] <= p["reorder_level"]
    ]
    rows.sort(key=lambda p: (p["stock_qty"] - p["reorder_level"], p["sku"]))
    return rows


# ---------------------------------------------------------------------------
# Tickets: opening, assignment, estimate, labor
# ---------------------------------------------------------------------------

def _open_ticket(
    store: Any,
    device: dict,
    issue: str,
    priority: str,
    received_on: str,
    due_on: str,
    technician_id: int | None,
    warranty_days: int,
    warranty_of_ticket_id: int | None,
) -> dict:
    """Insert a ticket plus its audit events. Caller holds a transaction."""
    ticket_id = store.add_ticket(
        device_id=device["id"],
        issue=issue,
        priority=priority,
        received_on=received_on,
        due_on=due_on,
        technician_id=technician_id,
        warranty_days=warranty_days,
        warranty_of_ticket_id=warranty_of_ticket_id,
    )
    if warranty_of_ticket_id is not None:
        _event(
            store,
            ticket_id,
            "opened",
            f"warranty claim for ticket {warranty_of_ticket_id}",
        )
    else:
        _event(store, ticket_id, "opened", f"priority {priority}, due {due_on}")
    if technician_id is not None:
        _event(store, ticket_id, "assigned", f"technician {technician_id}")
    return _get_ticket(store, ticket_id)


def open_ticket(
    store: Any,
    device_id: int,
    issue: str,
    priority: str = "normal",
    received_on: str | None = None,
    due_on: str | None = None,
    technician_id: int | None = None,
    warranty_days: int = domain.DEFAULT_WARRANTY_DAYS,
) -> dict:
    """Open a repair ticket on a device.

    ``due_on`` defaults by priority from ``received_on`` (urgent +1,
    high +3, normal +7, low +14 days); an explicit ``due_on`` must not
    be before ``received_on``.
    """
    device_id = _id(device_id, "device_id")
    if technician_id is not None:
        technician_id = _id(technician_id, "technician_id")
    issue = domain.clean_text(
        issue, "issue", required=True, max_length=domain.MAX_ISSUE_LENGTH
    )
    priority = domain.validate_priority(priority or "normal")
    received = (
        domain.parse_date(received_on, "received_on")
        if received_on
        else domain.today()
    )
    if due_on:
        due = domain.parse_date(due_on, "due_on")
        if due < received:
            raise ValidationError(
                "due_on must not be before received_on", field="due_on"
            )
    else:
        try:
            due = received + timedelta(
                days=domain.DUE_DAYS_BY_PRIORITY[priority])
        except OverflowError:
            raise ValidationError(
                "due_on would be out of range for this received_on; "
                "give an explicit due_on",
                field="due_on",
            ) from None
    if warranty_days is None:
        warranty_days = domain.DEFAULT_WARRANTY_DAYS
    warranty_days = domain.validate_int(
        warranty_days,
        "warranty_days",
        min_value=domain.MIN_WARRANTY_DAYS,
        max_value=domain.MAX_WARRANTY_DAYS,
    )
    with store.transaction():
        device = _get_device(store, device_id)
        if device["archived"]:
            raise ConflictError(f"device {device['id']} is archived")
        customer = _get_customer(store, device["customer_id"])
        if customer["archived"]:
            raise ConflictError(f"customer {customer['id']} is archived")
        technician = None
        if technician_id is not None:
            technician = _get_technician(store, technician_id)
            _check_assignable(store, technician)
        return _open_ticket(
            store,
            device,
            issue,
            priority,
            received.isoformat(),
            due.isoformat(),
            technician["id"] if technician else None,
            warranty_days,
            None,
        )


def assign_ticket(
    store: Any, ticket_id: int, technician_id: int | None
) -> dict:
    """Assign (or with ``None``, unassign) a technician.

    Reassignment is allowed while the ticket is non-terminal; the new
    technician must exist, not be archived, and be below capacity.
    """
    ticket_id = _id(ticket_id, "ticket_id")
    if technician_id is not None:
        technician_id = _id(technician_id, "technician_id")
    with store.transaction():
        ticket = _get_ticket(store, ticket_id)
        if not _is_open(ticket):
            raise ConflictError(
                f"ticket {ticket['id']} is {ticket['status']} and cannot "
                "be reassigned"
            )
        if technician_id is None:
            if ticket["technician_id"] is None:
                return ticket
            updated = store.update_ticket(ticket["id"], technician_id=None)
            _event(store, ticket["id"], "assigned", "unassigned")
            return updated
        technician = _get_technician(store, technician_id)
        if ticket["technician_id"] == technician["id"]:
            return ticket
        _check_assignable(store, technician, exclude_ticket_id=ticket["id"])
        updated = store.update_ticket(
            ticket["id"], technician_id=technician["id"]
        )
        _event(
            store, ticket["id"], "assigned",
            f"technician {technician['id']}")
        return updated


def _require_open(ticket: dict, action: str) -> None:
    if not _is_open(ticket):
        raise ConflictError(
            f"ticket {ticket['id']} is {ticket['status']}; {action} is "
            "only allowed on an open ticket"
        )


def set_estimate(store: Any, ticket_id: int, estimate_cents: int) -> dict:
    """Set the estimate; changing it resets any previous approval."""
    ticket_id = _id(ticket_id, "ticket_id")
    estimate_cents = domain.validate_money_cents(
        estimate_cents, "estimate_cents"
    )
    with store.transaction():
        ticket = _get_ticket(store, ticket_id)
        _require_open(ticket, "setting an estimate")
        if _is_warranty(ticket) and estimate_cents != 0:
            raise ConflictError(
                "warranty tickets are zero-charge; the estimate must stay 0"
            )
        if ticket["estimate_cents"] == estimate_cents:
            return ticket
        updated = store.update_ticket(
            ticket["id"],
            estimate_cents=estimate_cents,
            estimate_approved=0,
        )
        _event(
            store,
            ticket["id"],
            "estimate",
            f"estimate {domain.format_money(estimate_cents)}",
        )
        return updated


def approve_estimate(store: Any, ticket_id: int) -> dict:
    """Approve the current estimate; requires an estimate to exist."""
    ticket_id = _id(ticket_id, "ticket_id")
    with store.transaction():
        # The approval applies to the estimate value read inside this
        # transaction, so a concurrent estimate change cannot be
        # silently approved.
        ticket = _get_ticket(store, ticket_id)
        _require_open(ticket, "approving an estimate")
        if ticket["estimate_cents"] is None:
            raise ConflictError(
                f"ticket {ticket['id']} has no estimate to approve"
            )
        if ticket["estimate_approved"]:
            return ticket
        updated = store.update_ticket(ticket["id"], estimate_approved=1)
        _event(
            store,
            ticket["id"],
            "estimate_approved",
            f"estimate {domain.format_money(ticket['estimate_cents'])} approved",
        )
        return updated


def set_labor(store: Any, ticket_id: int, labor_cents: int) -> dict:
    ticket_id = _id(ticket_id, "ticket_id")
    labor_cents = domain.validate_money_cents(labor_cents, "labor_cents")
    with store.transaction():
        ticket = _get_ticket(store, ticket_id)
        _require_open(ticket, "setting labor")
        if _is_warranty(ticket) and labor_cents != 0:
            raise ConflictError(
                "warranty tickets are zero-charge; labor must stay 0"
            )
        if ticket["labor_cents"] == labor_cents:
            return ticket
        updated = store.update_ticket(ticket["id"], labor_cents=labor_cents)
        _event(
            store,
            ticket["id"],
            "labor",
            f"labor {domain.format_money(labor_cents)}",
        )
        return updated


# ---------------------------------------------------------------------------
# Ticket status workflow
# ---------------------------------------------------------------------------

def change_status(
    store: Any,
    ticket_id: int,
    new_status: str,
    on_date: str | None = None,
) -> dict:
    """Move a ticket through the status workflow.

    Enforces ``domain.ALLOWED_TRANSITIONS`` and the estimate-approval
    gate for entering ``in_repair`` from ``awaiting_approval`` (or from
    ``diagnosing`` when an unapproved estimate exists; with no estimate
    at all, ``diagnosing -> in_repair`` is allowed directly).
    Delivering stamps ``delivered_on`` (``on_date`` or today, never
    before ``received_on``). Cancelling returns every not-yet-returned
    part line to stock exactly once and flags the lines
    ``stock_returned``; the lines stay listed but no longer charge.
    """
    ticket_id = _id(ticket_id, "ticket_id")
    new_status = domain.validate_status(new_status, "new_status")
    # Every read/check happens inside the transaction (BEGIN IMMEDIATE),
    # so two connections cannot both pass the transition check: a second
    # concurrent cancel re-reads status=cancelled and fails, and parts
    # are returned exactly once with a single status event.
    with store.transaction():
        ticket = _get_ticket(store, ticket_id)
        current = ticket["status"]
        allowed = domain.ALLOWED_TRANSITIONS.get(current, frozenset())
        if new_status not in allowed:
            raise ConflictError(
                f"ticket {ticket['id']} cannot move from {current} to "
                f"{new_status}"
            )
        if new_status == "in_repair" and current in (
            "awaiting_approval",
            "diagnosing",
        ):
            if ticket["estimate_cents"] is not None and not ticket[
                "estimate_approved"
            ]:
                raise ConflictError(
                    f"ticket {ticket['id']} needs an approved estimate "
                    "before repair can start"
                )
            if (current == "awaiting_approval"
                    and ticket["estimate_cents"] is None):
                raise ConflictError(
                    f"ticket {ticket['id']} is awaiting approval but has "
                    "no estimate"
                )
        fields: dict[str, Any] = {"status": new_status}
        if new_status == "delivered":
            delivered = (
                domain.parse_date(on_date, "on_date")
                if on_date else domain.today()
            )
            received = domain.parse_date(
                ticket["received_on"], "received_on")
            if delivered < received:
                raise ValidationError(
                    "delivered_on must not be before received_on",
                    field="on_date",
                )
            fields["delivered_on"] = delivered.isoformat()
        if new_status == "cancelled":
            returned = []
            for line in store.list_ticket_parts(ticket["id"]):
                if line["stock_returned"]:
                    continue
                store.adjust_stock(
                    line["part_id"], line["qty"], allow_above_cap=True)
                store.update_ticket_part(
                    ticket["id"], line["part_id"], stock_returned=1
                )
                returned.append(f"part {line['part_id']} x{line['qty']}")
            if returned:
                _event(
                    store,
                    ticket["id"],
                    "parts_returned",
                    "returned to stock: " + ", ".join(returned),
                )
        updated = store.update_ticket(ticket["id"], **fields)
        detail = f"{current} -> {new_status}"
        if new_status == "delivered":
            detail += f" on {fields['delivered_on']}"
        _event(store, ticket["id"], "status", detail)
        return updated


# ---------------------------------------------------------------------------
# Parts on tickets and payments
# ---------------------------------------------------------------------------

def add_part_to_ticket(
    store: Any, ticket_id: int, part_id: int, qty: int
) -> dict:
    """Add ``qty`` of a part to an open ticket, decrementing stock.

    The part's current unit price is snapshotted on the line (0 for
    warranty tickets). Adding the same part again merges quantities
    only if the snapshot still matches the price that would be charged
    now; otherwise a ConflictError tells the caller to remove the line
    first. Stock check, decrement, and line write happen in one
    transaction, so stock can never go negative or drift from lines.
    Returns the stored ticket-part line.
    """
    ticket_id = _id(ticket_id, "ticket_id")
    part_id = _id(part_id, "part_id")
    qty = domain.validate_qty(qty)
    with store.transaction():
        # Re-read and re-validate everything inside the transaction so
        # concurrent status/archival/price changes are seen.
        ticket = _get_ticket(store, ticket_id)
        _require_open(ticket, "adding parts")
        part = _get_part(store, part_id)
        if part["archived"]:
            raise ConflictError(
                f"part {part['id']} ({part['sku']}) is archived")
        charge_cents = (
            0 if _is_warranty(ticket) else part["unit_price_cents"])
        if part["stock_qty"] < qty:
            raise ConflictError(
                f"insufficient stock for part {part['sku']}: "
                f"have {part['stock_qty']}, need {qty}"
            )
        existing = store.get_ticket_part(ticket["id"], part["id"])
        if existing is not None and not existing["stock_returned"]:
            if existing["unit_price_cents"] != charge_cents:
                raise ConflictError(
                    f"part {part['sku']} is already on ticket "
                    f"{ticket['id']} at "
                    f"{domain.format_money(existing['unit_price_cents'])}; "
                    "remove that line first to re-add it at the current "
                    f"price {domain.format_money(charge_cents)}"
                )
            new_qty = domain.validate_qty(existing["qty"] + qty)
            store.adjust_stock(part["id"], -qty)
            line = store.update_ticket_part(
                ticket["id"], part["id"], qty=new_qty
            )
        elif existing is not None:
            # Line exists but was returned (only possible after a cancel,
            # which is terminal, so this is defensive): reactivate it.
            store.adjust_stock(part["id"], -qty)
            line = store.update_ticket_part(
                ticket["id"],
                part["id"],
                qty=qty,
                unit_price_cents=charge_cents,
                stock_returned=0,
            )
        else:
            store.adjust_stock(part["id"], -qty)
            line = store.add_ticket_part(
                ticket["id"], part["id"], qty, charge_cents
            )
        _event(
            store,
            ticket["id"],
            "part_added",
            f"part {part['id']} ({part['sku']}) x{qty} at "
            f"{domain.format_money(charge_cents)}",
        )
        return line


def remove_part_from_ticket(
    store: Any, ticket_id: int, part_id: int
) -> dict:
    """Remove a part line from an open ticket and return its stock."""
    ticket_id = _id(ticket_id, "ticket_id")
    part_id = _id(part_id, "part_id")
    with store.transaction():
        ticket = _get_ticket(store, ticket_id)
        _require_open(ticket, "removing parts")
        part = _get_part(store, part_id)
        line = store.get_ticket_part(ticket["id"], part["id"])
        if line is None:
            raise NotFoundError(
                f"part {part['id']} is not on ticket {ticket['id']}"
            )
        if not line["stock_returned"]:
            store.adjust_stock(
                part["id"], line["qty"], allow_above_cap=True)
        store.delete_ticket_part(ticket["id"], part["id"])
        _event(
            store,
            ticket["id"],
            "part_removed",
            f"part {part['id']} ({part['sku']}) x{line['qty']} "
            "returned to stock",
        )
        return line


def record_payment(
    store: Any,
    ticket_id: int,
    amount_cents: int,
    paid_on: str | None = None,
    method: str = "cash",
    note: str = "",
) -> dict:
    """Record a payment on a non-cancelled, non-warranty ticket.

    Overpayment is allowed and shows up as a negative balance (credit).
    Returns the stored payment row.
    """
    ticket_id = _id(ticket_id, "ticket_id")
    amount_cents = domain.validate_money_cents(
        amount_cents, "amount_cents", allow_zero=False
    )
    paid = domain.parse_date(paid_on, "paid_on") if paid_on else domain.today()
    method = domain.validate_payment_method(method or "cash")
    note = domain.clean_text(note, "note", max_length=domain.MAX_NOTE_LENGTH)
    with store.transaction():
        ticket = _get_ticket(store, ticket_id)
        if ticket["status"] == "cancelled":
            raise ConflictError(
                f"ticket {ticket['id']} is cancelled; "
                "payments are not accepted"
            )
        if _is_warranty(ticket):
            raise ConflictError(
                "warranty tickets are zero-charge; "
                "payments are not accepted"
            )
        payment_id = store.add_payment(
            ticket["id"], amount_cents, paid.isoformat(), method, note
        )
        _event(
            store,
            ticket["id"],
            "payment",
            f"{domain.format_money(amount_cents)} via {method} "
            f"on {paid.isoformat()}",
        )
        for payment in store.list_payments(ticket["id"]):
            if payment["id"] == payment_id:
                return payment
        raise NotFoundError(f"payment {payment_id} not found")  # defensive


# ---------------------------------------------------------------------------
# Totals and detail
# ---------------------------------------------------------------------------

def _total_cents(store: Any, ticket: dict) -> int:
    parts_cents = sum(
        line["qty"] * line["unit_price_cents"]
        for line in store.list_ticket_parts(ticket["id"])
        if not line["stock_returned"]
    )
    return ticket["labor_cents"] + parts_cents


def _paid_cents(store: Any, ticket_id: int) -> int:
    return sum(p["amount_cents"] for p in store.list_payments(ticket_id))


def ticket_total_cents(store: Any, ticket_id: int) -> int:
    """Labor plus non-returned part lines at snapshot prices."""
    return _total_cents(store, _get_ticket(store, ticket_id))


def ticket_paid_cents(store: Any, ticket_id: int) -> int:
    ticket = _get_ticket(store, ticket_id)
    return _paid_cents(store, ticket["id"])


def ticket_balance_cents(store: Any, ticket_id: int) -> int:
    """Total minus paid; negative means the customer is in credit."""
    ticket = _get_ticket(store, ticket_id)
    return _total_cents(store, ticket) - _paid_cents(store, ticket["id"])


def ticket_detail(store: Any, ticket_id: int) -> dict:
    """Full ticket view: ticket, device, customer, technician, parts
    (enriched with SKU/name and line totals), payments, events, totals.
    """
    ticket = _get_ticket(store, ticket_id)
    device = _get_device(store, ticket["device_id"])
    customer = _get_customer(store, device["customer_id"])
    technician = (
        store.get_technician(ticket["technician_id"])
        if ticket["technician_id"] is not None
        else None
    )
    parts = []
    for line in store.list_ticket_parts(ticket["id"]):
        part = store.get_part(line["part_id"])
        enriched = dict(line)
        enriched["sku"] = part["sku"] if part else ""
        enriched["part_name"] = part["name"] if part else ""
        enriched["line_total_cents"] = (
            0
            if line["stock_returned"]
            else line["qty"] * line["unit_price_cents"]
        )
        parts.append(enriched)
    total = _total_cents(store, ticket)
    paid = _paid_cents(store, ticket["id"])
    return {
        "ticket": ticket,
        "device": device,
        "customer": customer,
        "technician": technician,
        "parts": parts,
        "payments": store.list_payments(ticket["id"]),
        "events": store.list_events(ticket["id"]),
        "total_cents": total,
        "paid_cents": paid,
        "balance_cents": total - paid,
    }


# ---------------------------------------------------------------------------
# Warranty claims
# ---------------------------------------------------------------------------

def warranty_claim(
    store: Any,
    ticket_id: int,
    claim_on: str | None = None,
    issue: str | None = None,
) -> dict:
    """Open a zero-charge warranty ticket from a delivered ticket.

    The claim date must fall within ``delivered_on + warranty_days``
    (inclusive). The new ticket is on the same device, priority high,
    issue prefixed ``"Warranty claim: "``, and linked via
    ``warranty_of_ticket_id``. A warranty ticket cannot itself spawn a
    claim. Returns the new ticket row. There is no cap on the number of
    claims per original ticket within the warranty window (see
    docs/USER_GUIDE.md); claims are refused if the device or customer
    has been archived.
    """
    ticket_id = _id(ticket_id, "ticket_id")
    claim = (
        domain.parse_date(claim_on, "claim_on") if claim_on else domain.today()
    )
    with store.transaction():
        original = _get_ticket(store, ticket_id)
        if _is_warranty(original):
            raise ConflictError(
                f"ticket {original['id']} is itself a warranty claim and "
                "cannot spawn another claim"
            )
        if original["status"] != "delivered" or not original["delivered_on"]:
            raise ConflictError(
                f"ticket {original['id']} is {original['status']}; "
                "warranty claims require a delivered ticket"
            )
        delivered = domain.parse_date(original["delivered_on"], "delivered_on")
        try:
            warranty_end = delivered + timedelta(
                days=original["warranty_days"])
        except OverflowError:
            warranty_end = date.max
        if claim < delivered:
            raise ValidationError(
                "claim_on must not be before the delivery date",
                field="claim_on",
            )
        if claim > warranty_end:
            raise ConflictError(
                f"ticket {original['id']} warranty ended on "
                f"{warranty_end.isoformat()}; claim date "
                f"{claim.isoformat()} is outside warranty"
            )
        device = _get_device(store, original["device_id"])
        if device["archived"]:
            raise ConflictError(f"device {device['id']} is archived")
        customer = _get_customer(store, device["customer_id"])
        if customer["archived"]:
            raise ConflictError(f"customer {customer['id']} is archived")
        issue_text = domain.clean_text(
            issue, "issue", max_length=domain.MAX_ISSUE_LENGTH
        )
        if not issue_text:
            issue_text = original["issue"]
        if not issue_text.lower().startswith("warranty claim:"):
            issue_text = f"Warranty claim: {issue_text}"
        issue_text = issue_text[: domain.MAX_ISSUE_LENGTH]
        try:
            due = claim + timedelta(
                days=domain.DUE_DAYS_BY_PRIORITY["high"])
        except OverflowError:
            raise ValidationError(
                "claim_on is too late to schedule a warranty ticket",
                field="claim_on",
            ) from None
        new_ticket = _open_ticket(
            store,
            device,
            issue_text,
            "high",
            claim.isoformat(),
            due.isoformat(),
            None,
            0,
            original["id"],
        )
        _event(
            store,
            original["id"],
            "warranty_claim",
            f"claim opened as ticket {new_ticket['id']} "
            f"on {claim.isoformat()}",
        )
        return new_ticket


# ---------------------------------------------------------------------------
# Demo seed
# ---------------------------------------------------------------------------

def _seed_demo_inner(store: Any) -> dict:
    """Seed fictional ``DEMO``-prefixed data for evaluation.

    Refuses when any customer already exists, so it is safe to run once
    on a fresh database and never mixes demo rows into real data. The
    scenario covers several statuses, including one overdue ticket, one
    ready ticket with arrears, one delivered ticket still in warranty,
    and one low-stock part. Dates are relative to today.
    """
    if store.list_customers(include_archived=True):
        raise ConflictError(
            "demo data refused: customers already exist in this database"
        )
    today = domain.today()

    def days_ago(n: int) -> str:
        return (today - timedelta(days=n)).isoformat()

    def days_ahead(n: int) -> str:
        return (today + timedelta(days=n)).isoformat()

    tech_phones = add_technician(
        store, "DEMO Alex Technician", "phones", max_open_tickets=10
    )
    tech_laptops = add_technician(
        store, "DEMO Sam Technician", "laptops", max_open_tickets=10
    )
    alice = add_customer(
        store, "DEMO Alice Example", "demo.alice@example.com", "050-0000001"
    )
    bob = add_customer(
        store, "DEMO Bob Example", "demo.bob@example.com", "050-0000002"
    )
    carol = add_customer(
        store, "DEMO Carol Example", "demo.carol@example.com", "050-0000003"
    )
    alice_phone = add_device(
        store, alice["id"], "phone", "DEMO Brand", "DEMO Phone X",
        "DEMO-SER-001",
    )
    bob_laptop = add_device(
        store, bob["id"], "laptop", "DEMO Brand", "DEMO Laptop Pro",
        "DEMO-SER-002",
    )
    carol_tablet = add_device(
        store, carol["id"], "tablet", "DEMO Brand", "DEMO Tablet Air",
        "DEMO-SER-003",
    )
    screen = add_part(store, "DEMO-SCR-01", "DEMO phone screen", 14900, 5, 2)
    battery = add_part(store, "DEMO-BAT-01", "DEMO battery", 4900, 1, 3)
    ssd = add_part(store, "DEMO-SSD-01", "DEMO SSD 512GB", 8900, 4, 1)

    ticket_ids: list[int] = []

    # Overdue: received 10 days ago, due 3 days ago, still diagnosing.
    overdue = open_ticket(
        store,
        bob_laptop["id"],
        "DEMO laptop will not boot",
        priority="normal",
        received_on=days_ago(10),
        due_on=days_ago(3),
        technician_id=tech_laptops["id"],
    )
    change_status(store, overdue["id"], "diagnosing")
    set_estimate(store, overdue["id"], 12000)
    ticket_ids.append(overdue["id"])

    # Ready with arrears: repaired, part fitted, only partly paid.
    ready = open_ticket(
        store,
        alice_phone["id"],
        "DEMO cracked screen",
        priority="high",
        received_on=days_ago(6),
        due_on=days_ahead(1),
        technician_id=tech_phones["id"],
    )
    change_status(store, ready["id"], "diagnosing")
    set_estimate(store, ready["id"], 19900)
    change_status(store, ready["id"], "awaiting_approval")
    approve_estimate(store, ready["id"])
    change_status(store, ready["id"], "in_repair")
    add_part_to_ticket(store, ready["id"], screen["id"], 1)
    set_labor(store, ready["id"], 8000)
    change_status(store, ready["id"], "quality_check")
    change_status(store, ready["id"], "ready")
    record_payment(
        store, ready["id"], 5000, paid_on=days_ago(1),
        method="card", note="DEMO partial payment",
    )
    ticket_ids.append(ready["id"])

    # Delivered two days ago, paid in full, still within warranty.
    delivered = open_ticket(
        store,
        carol_tablet["id"],
        "DEMO battery drains quickly",
        priority="normal",
        received_on=days_ago(12),
        due_on=days_ago(5),
        technician_id=tech_phones["id"],
        warranty_days=90,
    )
    change_status(store, delivered["id"], "diagnosing")
    change_status(store, delivered["id"], "in_repair")
    add_part_to_ticket(store, delivered["id"], battery["id"], 1)
    set_labor(store, delivered["id"], 6000)
    change_status(store, delivered["id"], "quality_check")
    change_status(store, delivered["id"], "ready")
    change_status(store, delivered["id"], "delivered", on_date=days_ago(2))
    record_payment(
        store,
        delivered["id"],
        ticket_total_cents(store, delivered["id"]),
        paid_on=days_ago(2),
        method="cash",
        note="DEMO payment in full",
    )
    ticket_ids.append(delivered["id"])

    # Fresh ticket, still in "received".
    fresh = open_ticket(
        store,
        bob_laptop["id"],
        "DEMO fan is noisy",
        priority="low",
        received_on=days_ago(0),
    )
    ticket_ids.append(fresh["id"])

    # Awaiting estimate approval, with an SSD earmarked in the estimate.
    awaiting = open_ticket(
        store,
        carol_tablet["id"],
        "DEMO storage upgrade requested",
        priority="normal",
        received_on=days_ago(2),
        technician_id=tech_laptops["id"],
    )
    change_status(store, awaiting["id"], "diagnosing")
    set_estimate(store, awaiting["id"], ssd["unit_price_cents"] + 4000)
    change_status(store, awaiting["id"], "awaiting_approval")
    ticket_ids.append(awaiting["id"])

    return {
        "customers": 3,
        "technicians": 2,
        "devices": 3,
        "parts": 3,
        "tickets": len(ticket_ids),
        "ticket_ids": ticket_ids,
        "overdue_ticket_id": overdue["id"],
        "ready_ticket_id": ready["id"],
        "delivered_ticket_id": delivered["id"],
    }


def seed_demo(store: Any) -> dict:
    """Seed fictional ``DEMO`` data atomically (see _seed_demo_inner).

    The whole seed runs in a single transaction: pre-existing demo
    entities are checked first, and any failure leaves the database
    exactly as it was, so seeding can be retried after fixing the cause.
    """
    with store.transaction():
        demo_emails = {
            "demo.alice@example.com",
            "demo.bob@example.com",
            "demo.carol@example.com",
        }
        for customer in store.list_customers(include_archived=True):
            if (customer.get("email") or "").casefold() in demo_emails:
                raise ConflictError(
                    "demo data refused: demo customers already exist "
                    "in this database"
                )
        for sku in ("DEMO-SCR-01", "DEMO-BAT-01", "DEMO-SSD-01"):
            if store.find_part_by_sku(sku) is not None:
                raise ConflictError(
                    f"demo data refused: demo part {sku} already exists "
                    "in this database"
                )
        for serial in ("DEMO-SER-001", "DEMO-SER-002", "DEMO-SER-003"):
            if store.find_device_by_serial(serial) is not None:
                raise ConflictError(
                    "demo data refused: a demo device already exists "
                    "in this database"
                )
        return _seed_demo_inner(store)
