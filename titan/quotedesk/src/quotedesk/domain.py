"""Pure domain logic: exact Decimal money math, VAT, statuses, reminders.

All money is :class:`decimal.Decimal`, quantized to agorot (0.01 ILS)
with ROUND_HALF_UP at every documented step. No float ever touches a
price: floats passed in are rejected so binary rounding cannot sneak in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable, Optional, Sequence

from .errors import StateError, ValidationError

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
DEFAULT_VAT_RATE = Decimal("18")  # percent, Israel standard rate
MAX_ITEMS_PER_QUOTE = 200
MAX_QTY = Decimal("1000000")
MAX_UNIT_PRICE = Decimal("100000000")

STATUSES = ("draft", "sent", "approved", "rejected")
# Allowed status transitions. Approved is terminal (a new quote should be
# issued for changes); rejected may be reopened to draft.
TRANSITIONS = {
    "draft": {"sent", "rejected"},
    "sent": {"approved", "rejected", "draft"},
    "approved": set(),
    "rejected": {"draft"},
}

_PHONE_RE = re.compile(r"^[+0-9][0-9\- ]{5,19}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DEALER_RE = re.compile(r"^[0-9]{5,15}$")


def q2(value: Decimal) -> Decimal:
    """Quantize to agorot, half-up."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_decimal(value, field_name: str) -> Decimal:
    """Parse a Decimal from str/int/Decimal; reject float/bool/NaN/inf."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValidationError(f"{field_name} must be given as text, not a float")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", "").replace("₪", "").strip()
        if not text:
            raise ValidationError(f"{field_name} is required")
        try:
            result = Decimal(text)
        except InvalidOperation:
            raise ValidationError(f"{field_name} is not a valid number: {value!r}")
    else:
        raise ValidationError(f"{field_name} is not a valid number: {value!r}")
    if not result.is_finite():
        raise ValidationError(f"{field_name} must be a finite number")
    return result


def parse_money(value, field_name: str = "amount") -> Decimal:
    result = parse_decimal(value, field_name)
    if result < 0:
        raise ValidationError(f"{field_name} must not be negative")
    if result > MAX_UNIT_PRICE:
        raise ValidationError(f"{field_name} is unreasonably large")
    return q2(result)


def parse_quantity(value, field_name: str = "quantity") -> Decimal:
    result = parse_decimal(value, field_name)
    if result <= 0:
        raise ValidationError(f"{field_name} must be greater than zero")
    if result > MAX_QTY:
        raise ValidationError(f"{field_name} is unreasonably large")
    # At most 3 decimal places (e.g. 2.5 hours, 0.125 ton).
    if result != result.quantize(Decimal("0.001")):
        raise ValidationError(f"{field_name} may have at most 3 decimal places")
    return result.normalize() if result == result.to_integral() else result


def parse_percent(value, field_name: str) -> Decimal:
    result = parse_decimal(value, field_name)
    if result < 0 or result > 100:
        raise ValidationError(f"{field_name} must be between 0 and 100")
    return result


def format_ils(amount) -> str:
    """Format Decimal money as e.g. ``1,234.50 ₪`` (minus sign first)."""
    value = q2(parse_decimal(amount, "amount"))
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value):,.2f} ₪"


def format_qty(qty) -> str:
    value = parse_decimal(qty, "quantity")
    text = format(value.normalize(), "f")
    return text


def clean_text(value, field_name: str, *, required: bool = False,
               max_len: int = 500) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        text = str(value).strip()
    if required and not text:
        raise ValidationError(f"{field_name} is required")
    if len(text) > max_len:
        raise ValidationError(f"{field_name} is too long (max {max_len} characters)")
    if "\x00" in text:
        raise ValidationError(f"{field_name} contains invalid characters")
    return text


def validate_phone(value, field_name: str = "phone") -> str:
    text = clean_text(value, field_name, max_len=30)
    if text and not _PHONE_RE.match(text):
        raise ValidationError(f"{field_name} does not look like a phone number")
    return text


def validate_email(value, field_name: str = "email") -> str:
    text = clean_text(value, field_name, max_len=254)
    if text and not _EMAIL_RE.match(text):
        raise ValidationError(f"{field_name} does not look like an email address")
    return text


def validate_dealer_number(value) -> str:
    """Israeli dealer/company number (osek / company registration)."""
    text = clean_text(value, "dealer number", max_len=20).replace("-", "").replace(" ", "")
    if text and not _DEALER_RE.match(text):
        raise ValidationError("dealer number must be 5-15 digits")
    return text


def parse_date(value, field_name: str = "date") -> date:
    if isinstance(value, date):
        return value
    text = clean_text(value, field_name, required=True, max_len=10)
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"{field_name} must be an ISO date (YYYY-MM-DD)")


@dataclass(frozen=True)
class LineItem:
    description: str
    quantity: Decimal
    unit_price: Decimal
    unit: str = ""
    catalog_id: Optional[int] = None

    @property
    def line_total(self) -> Decimal:
        return q2(self.quantity * self.unit_price)

    @classmethod
    def build(cls, description, quantity, unit_price, unit="",
              catalog_id=None) -> "LineItem":
        return cls(
            description=clean_text(description, "item description",
                                   required=True, max_len=300),
            quantity=parse_quantity(quantity),
            unit_price=parse_money(unit_price, "unit price"),
            unit=clean_text(unit, "unit", max_len=30),
            catalog_id=catalog_id,
        )


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal          # sum of line totals, before discount
    discount_amount: Decimal   # amount taken off
    net: Decimal               # before VAT, after discount
    vat_amount: Decimal
    total: Decimal             # final, including VAT
    vat_rate: Decimal
    vat_included: bool


def compute_totals(items: Sequence[LineItem], *,
                   discount_percent=Decimal("0"),
                   discount_amount=Decimal("0"),
                   vat_rate=DEFAULT_VAT_RATE,
                   vat_included: bool = False) -> Totals:
    """Exact totals.

    Prices are ex-VAT unless ``vat_included`` (then line prices already
    contain VAT and the net/VAT split is derived from the gross).
    Discount is either a percent of the subtotal or a fixed amount,
    never both, and never more than the subtotal.
    """
    if not items:
        raise ValidationError("a quote needs at least one item")
    if len(items) > MAX_ITEMS_PER_QUOTE:
        raise ValidationError(f"a quote may have at most {MAX_ITEMS_PER_QUOTE} items")
    pct = parse_percent(discount_percent, "discount percent")
    fixed = parse_money(discount_amount, "discount amount")
    if pct > 0 and fixed > 0:
        raise ValidationError("use either a percent discount or a fixed discount, not both")
    rate = parse_percent(vat_rate, "VAT rate")
    subtotal = q2(sum((i.line_total for i in items), ZERO))
    if pct > 0:
        discount = q2(subtotal * pct / Decimal("100"))
    else:
        discount = fixed
    if discount > subtotal:
        raise ValidationError("discount must not exceed the subtotal")
    after = q2(subtotal - discount)
    if vat_included:
        total = after
        if rate == 0:
            net, vat = total, ZERO
        else:
            net = q2(total / (Decimal("1") + rate / Decimal("100")))
            vat = q2(total - net)
    else:
        net = after
        vat = q2(net * rate / Decimal("100"))
        total = q2(net + vat)
    return Totals(subtotal=subtotal, discount_amount=discount, net=net,
                  vat_amount=vat, total=total, vat_rate=rate,
                  vat_included=bool(vat_included))


def check_transition(current: str, target: str) -> None:
    if current not in STATUSES:
        raise ValidationError(f"unknown status: {current!r}")
    if target not in STATUSES:
        raise ValidationError(f"unknown status: {target!r}")
    if current == target:
        raise StateError(f"quote is already {target}")
    if target not in TRANSITIONS[current]:
        raise StateError(f"cannot move a quote from {current} to {target}")


def quote_number(prefix: str, year: int, seq: int) -> str:
    prefix = clean_text(prefix or "QD", "number prefix", required=True, max_len=10)
    if not re.fullmatch(r"[A-Za-z0-9\-]+", prefix):
        raise ValidationError("number prefix may contain letters, digits and '-'")
    if seq < 1:
        raise ValidationError("sequence must be positive")
    return f"{prefix}-{year:04d}-{seq:04d}"


def is_expired(valid_until: Optional[date], status: str, today: date) -> bool:
    return bool(valid_until and status in ("draft", "sent") and today > valid_until)


def reminder_due(status: str, sent_date: Optional[date], issue_date: date,
                 days: int, today: date) -> bool:
    """A sent quote with no decision for at least ``days`` days."""
    if days < 0:
        raise ValidationError("reminder days must not be negative")
    if status != "sent":
        return False
    since = sent_date or issue_date
    return (today - since).days >= days


def days_waiting(sent_date: Optional[date], issue_date: date, today: date) -> int:
    return max(0, (today - (sent_date or issue_date)).days)


def default_valid_until(issue: date, validity_days: int) -> date:
    if validity_days < 0 or validity_days > 3650:
        raise ValidationError("validity days must be between 0 and 3650")
    return issue + timedelta(days=validity_days)
