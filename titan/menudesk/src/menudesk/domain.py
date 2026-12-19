"""Domain model and exact costing math for MenuDesk.

Definitions (the contract every other layer relies on):

* An *ingredient* is bought by the kilogram, by the litre, or by the
  piece (``unit``). ``price_per_unit`` is what one purchased unit costs.
* ``waste_percent`` is the share of the purchased quantity that never
  reaches a plate (trimming, peeling, spoilage). To end up with one
  usable unit you must buy ``1 / (1 - waste/100)`` units, so the
  *effective* cost of one usable unit is
  ``price_per_unit / (1 - waste_percent/100)``.
* A *dish* is a recipe: lines of (ingredient, quantity) where the
  quantity is expressed in the ingredient's own unit (kg / litre /
  pieces) and means the *usable* amount on the plate. Dish cost is
  the sum of ``quantity * effective unit cost`` over its lines.
* ``sale_price`` is stored **before VAT** (ex-VAT). Food-cost percent
  is ``dish_cost / sale_price * 100``. The price including VAT is
  ``sale_price * (1 + VAT_RATE)`` with ``VAT_RATE = 18%``.
* The *recommended price* for a target food-cost percent ``t`` is
  ``dish_cost / (t/100)`` before VAT, and that times ``1.18`` with VAT.
* A dish is *over target* (flagged) when its food-cost percent is
  strictly greater than its target. Exactly on target is fine.

All arithmetic uses :class:`decimal.Decimal`; floats are rejected at
the boundary so binary rounding can never leak into money.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .errors import ValidationError

VAT_RATE = Decimal("0.18")
DEFAULT_TARGET_PERCENT = Decimal("30")
UNITS = ("kg", "liter", "unit")
CENT = Decimal("0.01")
TENTH_PERCENT = Decimal("0.1")


def to_decimal(value, field_name: str) -> Decimal:
    """Coerce ``value`` (str/int/Decimal) to a finite Decimal.

    Floats are rejected on purpose: ``Decimal(0.1)`` is not 0.1.
    """
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"{field_name} must be a number")
    if isinstance(value, float):
        raise ValidationError(f"{field_name} must be given as text, not float")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            raise ValidationError(f"{field_name} must not be empty")
        try:
            result = Decimal(text)
        except InvalidOperation:
            raise ValidationError(f"{field_name} is not a valid number: {value!r}") from None
    else:
        raise ValidationError(f"{field_name} must be a number")
    if not result.is_finite():
        raise ValidationError(f"{field_name} must be finite")
    return result


def money(value: Decimal) -> Decimal:
    """Round to agorot/cents for display, half-up."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def percent1(value: Decimal) -> Decimal:
    """Round a percent to one decimal place for display, half-up."""
    return value.quantize(TENTH_PERCENT, rounding=ROUND_HALF_UP)


def clean_name(value, field_name: str = "name") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field_name} must not be empty")
    name = " ".join(value.split())
    if len(name) > 120:
        raise ValidationError(f"{field_name} is too long (max 120 characters)")
    return name


def validate_unit(unit) -> str:
    if unit not in UNITS:
        raise ValidationError(f"unit must be one of {', '.join(UNITS)}")
    return unit


def validate_price(value, field_name: str = "price") -> Decimal:
    price = to_decimal(value, field_name)
    if price < 0:
        raise ValidationError(f"{field_name} must not be negative")
    return price


def validate_waste(value) -> Decimal:
    waste = to_decimal(value, "waste_percent")
    if waste < 0 or waste >= 100:
        raise ValidationError("waste_percent must be at least 0 and below 100")
    return waste


def validate_quantity(value) -> Decimal:
    qty = to_decimal(value, "quantity")
    if qty <= 0:
        raise ValidationError("quantity must be greater than zero")
    return qty


def validate_target(value) -> Decimal:
    target = to_decimal(value, "target_percent")
    if target <= 0 or target >= 100:
        raise ValidationError("target_percent must be above 0 and below 100")
    return target


@dataclass
class Ingredient:
    name: str
    unit: str
    price_per_unit: Decimal
    waste_percent: Decimal = Decimal("0")
    id: int | None = None

    def __post_init__(self):
        self.name = clean_name(self.name, "ingredient name")
        self.unit = validate_unit(self.unit)
        self.price_per_unit = validate_price(self.price_per_unit, "price_per_unit")
        self.waste_percent = validate_waste(self.waste_percent)

    @property
    def usable_fraction(self) -> Decimal:
        return Decimal("1") - self.waste_percent / Decimal("100")

    @property
    def effective_unit_cost(self) -> Decimal:
        """Cost of one usable unit after waste."""
        return self.price_per_unit / self.usable_fraction

    def line_cost(self, quantity) -> Decimal:
        return validate_quantity(quantity) * self.effective_unit_cost


@dataclass
class RecipeLine:
    ingredient_id: int
    quantity: Decimal
    ingredient: Ingredient | None = None

    def __post_init__(self):
        if not isinstance(self.ingredient_id, int) or self.ingredient_id <= 0:
            raise ValidationError("ingredient_id must be a positive integer")
        self.quantity = validate_quantity(self.quantity)

    @property
    def cost(self) -> Decimal:
        if self.ingredient is None:
            raise ValidationError("recipe line has no ingredient loaded")
        return self.ingredient.line_cost(self.quantity)


@dataclass
class Dish:
    name: str
    sale_price: Decimal  # before VAT
    category: str = "General"
    target_percent: Decimal | None = None  # None -> global target
    lines: list[RecipeLine] = field(default_factory=list)
    id: int | None = None

    def __post_init__(self):
        self.name = clean_name(self.name, "dish name")
        self.category = clean_name(self.category, "category")
        self.sale_price = validate_price(self.sale_price, "sale_price")
        if self.target_percent is not None:
            self.target_percent = validate_target(self.target_percent)

    # -- costing -----------------------------------------------------
    @property
    def cost(self) -> Decimal:
        total = Decimal("0")
        for line in self.lines:
            total += line.cost
        return total

    @property
    def sale_price_incl_vat(self) -> Decimal:
        return price_incl_vat(self.sale_price)

    @property
    def food_cost_percent(self) -> Decimal | None:
        """Cost as a percent of the ex-VAT sale price; None if free."""
        if self.sale_price == 0:
            return None
        return self.cost / self.sale_price * Decimal("100")

    @property
    def gross_profit(self) -> Decimal:
        return self.sale_price - self.cost

    @property
    def margin_percent(self) -> Decimal | None:
        if self.sale_price == 0:
            return None
        return self.gross_profit / self.sale_price * Decimal("100")

    def effective_target(self, global_target: Decimal) -> Decimal:
        return self.target_percent if self.target_percent is not None else validate_target(global_target)

    def is_over_target(self, global_target: Decimal) -> bool:
        pct = self.food_cost_percent
        if pct is None:
            return self.cost > 0  # giving away a dish that costs money
        return pct > self.effective_target(global_target)

    def recommended_price(self, global_target: Decimal) -> Decimal:
        """Ex-VAT price that puts this dish exactly on target."""
        return recommended_price(self.cost, self.effective_target(global_target))

    def recommended_price_incl_vat(self, global_target: Decimal) -> Decimal:
        return price_incl_vat(self.recommended_price(global_target))


def price_incl_vat(price_ex_vat) -> Decimal:
    return validate_price(price_ex_vat, "price") * (Decimal("1") + VAT_RATE)


def price_ex_vat(price_incl) -> Decimal:
    return validate_price(price_incl, "price_incl_vat") / (Decimal("1") + VAT_RATE)


def vat_amount(price_ex) -> Decimal:
    return validate_price(price_ex, "price") * VAT_RATE


def recommended_price(cost, target_percent) -> Decimal:
    cost = validate_price(cost, "cost")
    target = validate_target(target_percent)
    return cost / (target / Decimal("100"))


def food_cost_percent(cost, sale_price_ex_vat) -> Decimal | None:
    cost = validate_price(cost, "cost")
    price = validate_price(sale_price_ex_vat, "sale_price")
    if price == 0:
        return None
    return cost / price * Decimal("100")
