"""Application services: dashboard, what-if, demo seed data."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping

from .domain import (
    Analysis,
    BusinessType,
    Product,
    Settings,
    TrafficLight,
    analyze,
    quantize_money,
)
from .errors import ValidationError
from .store import Store

__all__ = [
    "Dashboard",
    "build_dashboard",
    "demo_products",
    "demo_settings",
    "seed_demo",
    "what_if",
]


@dataclass(frozen=True)
class Dashboard:
    settings: Settings
    analyses: tuple[Analysis, ...]  # sorted by profitability
    total_monthly_profit: Decimal
    total_monthly_revenue: Decimal
    counts: Mapping[TrafficLight, int]

    @property
    def product_count(self) -> int:
        return len(self.analyses)

    @property
    def best(self) -> Analysis | None:
        return self.analyses[0] if self.analyses else None

    @property
    def worst(self) -> Analysis | None:
        return self.analyses[-1] if self.analyses else None

    @property
    def losing(self) -> tuple[Analysis, ...]:
        return tuple(a for a in self.analyses if a.profit_per_order < 0)


def build_dashboard(store: Store) -> Dashboard:
    settings = store.get_settings()
    analyses = [analyze(p, settings) for p in store.list_products()]
    # Most profitable first: margin, then absolute profit, then SKU for
    # a fully deterministic order.
    analyses.sort(
        key=lambda a: (-a.margin_percent, -a.profit_per_order, a.product.sku)
    )
    counts = {light: 0 for light in TrafficLight}
    for analysis in analyses:
        counts[analysis.traffic_light] += 1
    return Dashboard(
        settings=settings,
        analyses=tuple(analyses),
        total_monthly_profit=quantize_money(
            sum((a.projected_monthly_profit for a in analyses), Decimal(0))
        ),
        total_monthly_revenue=quantize_money(
            sum((a.projected_monthly_revenue for a in analyses), Decimal(0))
        ),
        counts=counts,
    )


def what_if(
    store: Store, sku: str, changes: Mapping[str, Any]
) -> tuple[Analysis, Analysis]:
    """Return (before, after) analyses without saving anything."""
    if not changes:
        raise ValidationError("what-if needs at least one changed field")
    product = store.get_product(sku)
    assert product is not None
    settings = store.get_settings()
    changed = product.with_changes(**dict(changes))
    return analyze(product, settings), analyze(changed, settings)


def demo_settings() -> Settings:
    return Settings(
        business_type=BusinessType.AUTHORIZED,
        vat_rate_percent=Decimal("18"),
        platform_monthly_fee=Decimal("118.00"),
        platform_monthly_orders=100,
    )


def demo_products() -> list[Product]:
    """Fictional demo catalogue. No real business or personal data."""
    return [
        Product(
            sku="DEMO-CANDLE",
            name="נר ריחני בעבודת יד (דמו)",
            sale_price_incl_vat=Decimal("89.00"),
            product_cost=Decimal("23.60"),
            shipping_cost=Decimal("17.70"),
            packaging_cost=Decimal("3.54"),
            payment_fee_percent=Decimal("2.5"),
            returns_percent=Decimal("3"),
            ad_cost_per_sale=Decimal("11.80"),
            monthly_units=120,
        ),
        Product(
            sku="DEMO-MUG",
            name="ספל קרמיקה (דמו)",
            sale_price_incl_vat=Decimal("59.00"),
            product_cost=Decimal("17.70"),
            shipping_cost=Decimal("17.70"),
            packaging_cost=Decimal("2.36"),
            payment_fee_percent=Decimal("2.5"),
            returns_percent=Decimal("5"),
            ad_cost_per_sale=Decimal("8.85"),
            monthly_units=80,
        ),
        Product(
            sku="DEMO-BAG",
            name="תיק בד ממותג (דמו)",
            sale_price_incl_vat=Decimal("149.00"),
            product_cost=Decimal("47.20"),
            shipping_cost=Decimal("23.60"),
            packaging_cost=Decimal("4.72"),
            payment_fee_percent=Decimal("2.9"),
            returns_percent=Decimal("8"),
            ad_cost_per_sale=Decimal("29.50"),
            monthly_units=45,
        ),
        Product(
            sku="DEMO-STICKER",
            name="חבילת מדבקות (דמו)",
            sale_price_incl_vat=Decimal("29.00"),
            product_cost=Decimal("5.90"),
            shipping_cost=Decimal("11.80"),
            packaging_cost=Decimal("1.18"),
            payment_fee_percent=Decimal("3.5"),
            returns_percent=Decimal("1"),
            ad_cost_per_sale=Decimal("7.08"),
            monthly_units=200,
        ),
    ]


def seed_demo(store: Store, *, replace: bool = False) -> int:
    """Insert fictional demo data. Refuses to clobber unless replace."""
    if store.count_products() and not replace:
        raise ValidationError(
            "database already has products; pass --replace to overwrite "
            "with demo data"
        )
    return store.replace_all(demo_products(), demo_settings())
