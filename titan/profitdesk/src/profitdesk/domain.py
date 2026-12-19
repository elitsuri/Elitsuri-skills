"""Domain model and exact money math for ProfitDesk.

Model (documented in docs/SPEC.md; every figure is hand-verifiable)
-------------------------------------------------------------------
All money inputs are Israeli shekels (ILS) as actually paid/charged,
*including* VAT where VAT is charged:

* ``sale_price_incl_vat`` - what the customer pays for one unit.
* ``product_cost``, ``shipping_cost``, ``packaging_cost``,
  ``ad_cost_per_sale`` - what the seller pays, VAT included.
* ``payment_fee_percent`` - percent of the gross amount charged
  (the VAT-inclusive sale price), as card processors charge it.
* Platform fee - a monthly fee (VAT included) spread evenly over the
  store's monthly orders.
* ``returns_percent`` - share of placed orders that are returned.

Business type decides the VAT treatment:

* Authorized dealer (osek murshe): output VAT is extracted from the
  sale price (``price / 1.18`` at the default 18% rate) and input VAT
  on costs is assumed reclaimable, so every VAT-bearing cost is also
  divided by ``1 + vat_rate``. This is a modelling assumption, stated
  in the UI: if a cost carries no VAT (for example some foreign ad
  platforms), enter its VAT-inclusive equivalent or treat the result
  as approximate for that line.
* Exempt dealer (osek patur): no VAT is extracted and none is
  reclaimed; revenue and costs are taken at face value.

Expected profit per *placed* order, with ``r = returns_percent/100``:

    expected_revenue   = (1 - r) * net_revenue
    expected_prod_cost = (1 - r) * effective_product_cost
    profit = expected_revenue - expected_prod_cost
             - shipping - packaging - payment_fee
             - platform_per_order - ad_cost

A returned unit is assumed resellable (its product cost is recovered)
while shipping, packaging, the payment fee, the platform share and
the ad spend are sunk. That is the conservative, common convention.

Derived figures:

* ``margin_percent`` = profit / expected_revenue * 100.
* ``contribution_before_ads`` = profit + effective ad cost.
* ``max_ad_spend`` = the ad spend (gross, as paid) at which profit is
  exactly zero: contribution_before_ads grossed back up by VAT for an
  authorized dealer. It can be negative, meaning the product loses
  money even with zero ad spend.
* ``min_roas`` = sale_price_incl_vat / max_ad_spend (gross over
  gross), or ``None`` when max_ad_spend <= 0 (no ad spend breaks
  even). ``actual_roas`` = sale_price_incl_vat / ad_cost_per_sale, or
  ``None`` when ad spend is zero.
* Traffic light by margin: green >= 20%, yellow >= 5%, else red.

Rounding: every money component is quantized to agorot (0.01 ILS,
ROUND_HALF_UP) *before* summing, so a printed breakdown always adds
up exactly to the printed profit. Percents and ROAS are quantized to
2 and 4 decimal places respectively. Floats are rejected as money
inputs so binary floating point can never enter the ledger.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from typing import Any, Mapping, Optional

from .errors import ValidationError

__all__ = [
    "AGORA",
    "DEFAULT_VAT_RATE_PERCENT",
    "GREEN_MARGIN_PERCENT",
    "YELLOW_MARGIN_PERCENT",
    "Analysis",
    "BusinessType",
    "Product",
    "Settings",
    "TrafficLight",
    "analyze",
    "format_ils",
    "format_percent",
    "format_roas",
    "parse_decimal",
    "parse_money",
    "parse_percent",
    "quantize_money",
    "traffic_light_for_margin",
    "validate_name",
    "validate_sku",
]

AGORA = Decimal("0.01")
DEFAULT_VAT_RATE_PERCENT = Decimal("18")
GREEN_MARGIN_PERCENT = Decimal("20")
YELLOW_MARGIN_PERCENT = Decimal("5")

_MAX_MONEY = Decimal("100000000")  # sanity cap: 100M ILS per field
_SKU_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class BusinessType(str, Enum):
    AUTHORIZED = "authorized"  # osek murshe
    EXEMPT = "exempt"  # osek patur

    @classmethod
    def parse(cls, value: Any) -> "BusinessType":
        if isinstance(value, cls):
            return value
        text = str(value).strip().lower()
        aliases = {
            "authorized": cls.AUTHORIZED,
            "osek-murshe": cls.AUTHORIZED,
            "osek_murshe": cls.AUTHORIZED,
            "murshe": cls.AUTHORIZED,
            "exempt": cls.EXEMPT,
            "osek-patur": cls.EXEMPT,
            "osek_patur": cls.EXEMPT,
            "patur": cls.EXEMPT,
        }
        if text in aliases:
            return aliases[text]
        raise ValidationError(
            "business_type must be 'authorized' (osek murshe) or "
            "'exempt' (osek patur)"
        )


class TrafficLight(str, Enum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


def traffic_light_for_margin(margin_percent: Decimal) -> TrafficLight:
    if margin_percent >= GREEN_MARGIN_PERCENT:
        return TrafficLight.GREEN
    if margin_percent >= YELLOW_MARGIN_PERCENT:
        return TrafficLight.YELLOW
    return TrafficLight.RED


def quantize_money(value: Decimal) -> Decimal:
    return value.quantize(AGORA, rounding=ROUND_HALF_UP)


def parse_decimal(value: Any, field_name: str) -> Decimal:
    """Parse an exact Decimal from str/int/Decimal; reject float/bool."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValidationError(
            f"{field_name} must be given as text or Decimal, not float"
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", "").replace("₪", "").strip()
        if text.endswith("%"):
            text = text[:-1].strip()
        if not text:
            raise ValidationError(f"{field_name} is required")
        try:
            result = Decimal(text)
        except InvalidOperation:
            raise ValidationError(
                f"{field_name} is not a valid number: {value!r}"
            ) from None
    else:
        raise ValidationError(f"{field_name} is not a valid number: {value!r}")
    if not result.is_finite():
        raise ValidationError(f"{field_name} must be a finite number")
    return result


def parse_money(value: Any, field_name: str, *, allow_zero: bool = True) -> Decimal:
    result = parse_decimal(value, field_name)
    if result < 0:
        raise ValidationError(f"{field_name} must not be negative")
    if not allow_zero and result == 0:
        raise ValidationError(f"{field_name} must be greater than zero")
    if result > _MAX_MONEY:
        raise ValidationError(f"{field_name} is unreasonably large")
    return quantize_money(result)


def parse_percent(
    value: Any, field_name: str, *, max_value: Decimal = Decimal("100")
) -> Decimal:
    result = parse_decimal(value, field_name)
    if result < 0 or result > max_value:
        raise ValidationError(
            f"{field_name} must be between 0 and {max_value} percent"
        )
    return result.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def validate_sku(value: Any) -> str:
    text = str(value).strip()
    if not _SKU_RE.match(text):
        raise ValidationError(
            "sku must be 1-64 characters of letters, digits, '.', '_' or '-'"
        )
    return text


def validate_name(value: Any) -> str:
    text = str(value).strip()
    if not text:
        raise ValidationError("name is required")
    if len(text) > 200:
        raise ValidationError("name must be at most 200 characters")
    if any(ord(ch) < 32 for ch in text):
        raise ValidationError("name must not contain control characters")
    return text


def _validate_orders(value: Any, field_name: str) -> int:
    if isinstance(value, bool):
        raise ValidationError(f"{field_name} must be a whole number")
    if isinstance(value, str):
        text = value.strip()
        try:
            value = int(text, 10)
        except ValueError:
            raise ValidationError(
                f"{field_name} must be a whole number"
            ) from None
    if not isinstance(value, int):
        raise ValidationError(f"{field_name} must be a whole number")
    if value < 0 or value > 10_000_000:
        raise ValidationError(f"{field_name} must be between 0 and 10000000")
    return value


@dataclass(frozen=True)
class Settings:
    """Store-wide settings: business type and platform fee spread."""

    business_type: BusinessType = BusinessType.AUTHORIZED
    vat_rate_percent: Decimal = DEFAULT_VAT_RATE_PERCENT
    platform_monthly_fee: Decimal = Decimal("0.00")
    platform_monthly_orders: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "business_type", BusinessType.parse(self.business_type)
        )
        object.__setattr__(
            self,
            "vat_rate_percent",
            parse_percent(self.vat_rate_percent, "vat_rate_percent"),
        )
        object.__setattr__(
            self,
            "platform_monthly_fee",
            parse_money(self.platform_monthly_fee, "platform_monthly_fee"),
        )
        object.__setattr__(
            self,
            "platform_monthly_orders",
            _validate_orders(
                self.platform_monthly_orders, "platform_monthly_orders"
            ),
        )
        if self.platform_monthly_fee > 0 and self.platform_monthly_orders == 0:
            raise ValidationError(
                "platform_monthly_orders must be at least 1 when a "
                "platform monthly fee is set (the fee is spread over orders)"
            )

    @property
    def vat_divisor(self) -> Decimal:
        """1 + vat_rate for authorized dealers; 1 for exempt dealers."""
        if self.business_type is BusinessType.AUTHORIZED:
            return Decimal(1) + self.vat_rate_percent / Decimal(100)
        return Decimal(1)

    def platform_fee_per_order_gross(self) -> Decimal:
        if self.platform_monthly_fee == 0:
            return Decimal("0.00")
        return quantize_money(
            self.platform_monthly_fee / Decimal(self.platform_monthly_orders)
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "business_type": self.business_type.value,
            "vat_rate_percent": str(self.vat_rate_percent),
            "platform_monthly_fee": str(self.platform_monthly_fee),
            "platform_monthly_orders": str(self.platform_monthly_orders),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Settings":
        return cls(
            business_type=data.get("business_type", "authorized"),
            vat_rate_percent=data.get("vat_rate_percent", "18"),
            platform_monthly_fee=data.get("platform_monthly_fee", "0"),
            platform_monthly_orders=data.get("platform_monthly_orders", 0),
        )


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    sale_price_incl_vat: Decimal
    product_cost: Decimal = Decimal("0.00")
    shipping_cost: Decimal = Decimal("0.00")
    packaging_cost: Decimal = Decimal("0.00")
    payment_fee_percent: Decimal = Decimal("0")
    returns_percent: Decimal = Decimal("0")
    ad_cost_per_sale: Decimal = Decimal("0.00")
    monthly_units: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "sku", validate_sku(self.sku))
        object.__setattr__(self, "name", validate_name(self.name))
        object.__setattr__(
            self,
            "sale_price_incl_vat",
            parse_money(
                self.sale_price_incl_vat,
                "sale_price_incl_vat",
                allow_zero=False,
            ),
        )
        for fname in (
            "product_cost",
            "shipping_cost",
            "packaging_cost",
            "ad_cost_per_sale",
        ):
            object.__setattr__(
                self, fname, parse_money(getattr(self, fname), fname)
            )
        object.__setattr__(
            self,
            "payment_fee_percent",
            parse_percent(self.payment_fee_percent, "payment_fee_percent"),
        )
        returns = parse_percent(self.returns_percent, "returns_percent")
        if returns >= 100:
            raise ValidationError("returns_percent must be below 100")
        object.__setattr__(self, "returns_percent", returns)
        object.__setattr__(
            self, "monthly_units", _validate_orders(self.monthly_units, "monthly_units")
        )

    def with_changes(self, **changes: Any) -> "Product":
        unknown = set(changes) - {f for f in self.__dataclass_fields__}
        if unknown:
            raise ValidationError(
                f"unknown product field(s): {', '.join(sorted(unknown))}"
            )
        return replace(self, **changes)

    def to_dict(self) -> dict[str, str]:
        return {
            "sku": self.sku,
            "name": self.name,
            "sale_price_incl_vat": str(self.sale_price_incl_vat),
            "product_cost": str(self.product_cost),
            "shipping_cost": str(self.shipping_cost),
            "packaging_cost": str(self.packaging_cost),
            "payment_fee_percent": str(self.payment_fee_percent),
            "returns_percent": str(self.returns_percent),
            "ad_cost_per_sale": str(self.ad_cost_per_sale),
            "monthly_units": str(self.monthly_units),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Product":
        required = ("sku", "name", "sale_price_incl_vat")
        for key in required:
            if key not in data or str(data[key]).strip() == "":
                raise ValidationError(f"product field {key} is required")
        return cls(
            sku=data["sku"],
            name=data["name"],
            sale_price_incl_vat=data["sale_price_incl_vat"],
            product_cost=data.get("product_cost", "0"),
            shipping_cost=data.get("shipping_cost", "0"),
            packaging_cost=data.get("packaging_cost", "0"),
            payment_fee_percent=data.get("payment_fee_percent", "0"),
            returns_percent=data.get("returns_percent", "0"),
            ad_cost_per_sale=data.get("ad_cost_per_sale", "0"),
            monthly_units=data.get("monthly_units", 0),
        )


@dataclass(frozen=True)
class Analysis:
    """Full per-order breakdown. All money fields are agorot-exact."""

    product: Product
    settings: Settings
    net_revenue: Decimal  # per kept order, VAT extracted if authorized
    expected_revenue: Decimal  # after expected returns
    expected_product_cost: Decimal
    shipping_cost: Decimal  # effective (VAT-reclaimed if authorized)
    packaging_cost: Decimal
    payment_fee: Decimal
    platform_fee_per_order: Decimal
    ad_cost: Decimal
    profit_per_order: Decimal
    margin_percent: Decimal
    contribution_before_ads: Decimal
    max_ad_spend: Decimal  # gross, as paid; may be negative
    min_roas: Optional[Decimal]
    actual_roas: Optional[Decimal]
    traffic_light: TrafficLight
    projected_monthly_profit: Decimal = field(default=Decimal("0.00"))
    projected_monthly_revenue: Decimal = field(default=Decimal("0.00"))

    @property
    def total_costs(self) -> Decimal:
        return (
            self.expected_product_cost
            + self.shipping_cost
            + self.packaging_cost
            + self.payment_fee
            + self.platform_fee_per_order
            + self.ad_cost
        )


def analyze(product: Product, settings: Settings) -> Analysis:
    divisor = settings.vat_divisor
    keep = Decimal(1) - product.returns_percent / Decimal(100)

    def effective(gross: Decimal) -> Decimal:
        return quantize_money(gross / divisor)

    net_revenue = effective(product.sale_price_incl_vat)
    expected_revenue = quantize_money(net_revenue * keep)
    expected_product_cost = quantize_money(
        effective(product.product_cost) * keep
    )
    shipping = effective(product.shipping_cost)
    packaging = effective(product.packaging_cost)
    payment_fee_gross = product.sale_price_incl_vat * (
        product.payment_fee_percent / Decimal(100)
    )
    payment_fee = effective(payment_fee_gross)
    platform = effective(settings.platform_fee_per_order_gross())
    ad_cost = effective(product.ad_cost_per_sale)

    profit = (
        expected_revenue
        - expected_product_cost
        - shipping
        - packaging
        - payment_fee
        - platform
        - ad_cost
    )
    if expected_revenue > 0:
        margin = (profit / expected_revenue * Decimal(100)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    else:  # pragma: no cover - price>0 and returns<100 prevent this
        margin = Decimal("0.00")

    contribution = profit + ad_cost
    max_ad_spend = quantize_money(contribution * divisor)
    min_roas = (
        (product.sale_price_incl_vat / max_ad_spend).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        if max_ad_spend > 0
        else None
    )
    actual_roas = (
        (product.sale_price_incl_vat / product.ad_cost_per_sale).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        if product.ad_cost_per_sale > 0
        else None
    )
    units = Decimal(product.monthly_units)
    return Analysis(
        product=product,
        settings=settings,
        net_revenue=net_revenue,
        expected_revenue=expected_revenue,
        expected_product_cost=expected_product_cost,
        shipping_cost=shipping,
        packaging_cost=packaging,
        payment_fee=payment_fee,
        platform_fee_per_order=platform,
        ad_cost=ad_cost,
        profit_per_order=profit,
        margin_percent=margin,
        contribution_before_ads=contribution,
        max_ad_spend=max_ad_spend,
        min_roas=min_roas,
        actual_roas=actual_roas,
        traffic_light=traffic_light_for_margin(margin),
        projected_monthly_profit=quantize_money(profit * units),
        projected_monthly_revenue=quantize_money(expected_revenue * units),
    )


def format_ils(value: Decimal) -> str:
    return f"{quantize_money(value):,.2f} ₪"


def format_percent(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}%"


def format_roas(value: Optional[Decimal]) -> str:
    if value is None:
        return "-"
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}x"
