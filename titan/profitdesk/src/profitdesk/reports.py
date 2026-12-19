"""Plain-text reports for the CLI (English). The web UI is Hebrew."""

from __future__ import annotations

from .domain import (
    Analysis,
    BusinessType,
    Settings,
    format_ils,
    format_percent,
    format_roas,
)
from .services import Dashboard

__all__ = [
    "render_analysis",
    "render_dashboard",
    "render_report",
    "render_settings",
    "render_what_if",
]

_LIGHT_LABEL = {"green": "GREEN ", "yellow": "YELLOW", "red": "RED   "}


def _business_label(settings: Settings) -> str:
    if settings.business_type is BusinessType.AUTHORIZED:
        return f"authorized dealer (osek murshe), VAT {format_percent(settings.vat_rate_percent)}"
    return "exempt dealer (osek patur), no VAT extraction"


def render_settings(settings: Settings) -> str:
    lines = [
        f"Business type: {_business_label(settings)}",
        f"Platform monthly fee: {format_ils(settings.platform_monthly_fee)} "
        f"spread over {settings.platform_monthly_orders} orders "
        f"({format_ils(settings.platform_fee_per_order_gross())} per order, gross)",
    ]
    return "\n".join(lines)


def render_analysis(analysis: Analysis) -> str:
    p = analysis.product
    lines = [
        f"{p.sku} - {p.name}",
        f"  Sale price (incl. VAT):     {format_ils(p.sale_price_incl_vat)}",
        f"  Net revenue per kept order: {format_ils(analysis.net_revenue)}",
        f"  Expected revenue (returns {format_percent(p.returns_percent)}): "
        f"{format_ils(analysis.expected_revenue)}",
        f"  Expected product cost:      -{format_ils(analysis.expected_product_cost)}",
        f"  Shipping:                   -{format_ils(analysis.shipping_cost)}",
        f"  Packaging:                  -{format_ils(analysis.packaging_cost)}",
        f"  Payment fee ({format_percent(p.payment_fee_percent)}):        "
        f"-{format_ils(analysis.payment_fee)}",
        f"  Platform share per order:   -{format_ils(analysis.platform_fee_per_order)}",
        f"  Ad cost per sale:           -{format_ils(analysis.ad_cost)}",
        f"  Net profit per order:       {format_ils(analysis.profit_per_order)}",
        f"  Margin:                     {format_percent(analysis.margin_percent)} "
        f"[{analysis.traffic_light.value}]",
        f"  Max ad spend before loss:   {format_ils(analysis.max_ad_spend)}",
        f"  Minimum ROAS:               {format_roas(analysis.min_roas)}",
        f"  Actual ROAS:                {format_roas(analysis.actual_roas)}",
        f"  Projected monthly profit:   "
        f"{format_ils(analysis.projected_monthly_profit)} "
        f"({p.monthly_units} units)",
    ]
    return "\n".join(lines)


def _table(dashboard: Dashboard) -> str:
    header = (
        f"{'SKU':<16} {'Light':<7} {'Profit/order':>13} {'Margin':>8} "
        f"{'Max ad':>11} {'Min ROAS':>9} {'Monthly':>13}  Name"
    )
    lines = [header, "-" * len(header)]
    for a in dashboard.analyses:
        lines.append(
            f"{a.product.sku:<16} {_LIGHT_LABEL[a.traffic_light.value]:<7} "
            f"{format_ils(a.profit_per_order):>13} "
            f"{format_percent(a.margin_percent):>8} "
            f"{format_ils(a.max_ad_spend):>11} "
            f"{format_roas(a.min_roas):>9} "
            f"{format_ils(a.projected_monthly_profit):>13}  {a.product.name}"
        )
    return "\n".join(lines)


def render_dashboard(dashboard: Dashboard) -> str:
    lines = [
        "ProfitDesk dashboard (sorted by profitability)",
        render_settings(dashboard.settings),
        "",
    ]
    if not dashboard.analyses:
        lines.append("No products yet. Add one or run seed-demo.")
        return "\n".join(lines)
    lines.append(_table(dashboard))
    lines += [
        "",
        f"Products: {dashboard.product_count} "
        f"(green {dashboard.counts[_light('green')]}, "
        f"yellow {dashboard.counts[_light('yellow')]}, "
        f"red {dashboard.counts[_light('red')]})",
        f"Projected monthly revenue: {format_ils(dashboard.total_monthly_revenue)}",
        f"Projected monthly profit:  {format_ils(dashboard.total_monthly_profit)}",
    ]
    return "\n".join(lines)


def _light(value: str):  # small helper to keep imports tidy
    from .domain import TrafficLight

    return TrafficLight(value)


def render_report(dashboard: Dashboard) -> str:
    lines = [render_dashboard(dashboard), ""]
    if dashboard.analyses:
        lines.append("Per-product breakdown")
        lines.append("=====================")
        for analysis in dashboard.analyses:
            lines.append(render_analysis(analysis))
            lines.append("")
        losing = dashboard.losing
        if losing:
            lines.append(
                "Losing money per order: "
                + ", ".join(a.product.sku for a in losing)
            )
        else:
            lines.append("No product loses money per order.")
    lines.append(
        "Note: planning estimate only, not tax advice. Authorized-dealer "
        "mode assumes input VAT on costs is reclaimable."
    )
    return "\n".join(lines)


def render_what_if(before: Analysis, after: Analysis) -> str:
    delta = after.profit_per_order - before.profit_per_order
    sign = "+" if delta >= 0 else ""
    return "\n".join(
        [
            f"What-if for {before.product.sku} (nothing saved)",
            f"  Profit per order: {format_ils(before.profit_per_order)} "
            f"-> {format_ils(after.profit_per_order)} "
            f"({sign}{format_ils(delta)})",
            f"  Margin: {format_percent(before.margin_percent)} "
            f"-> {format_percent(after.margin_percent)} "
            f"[{before.traffic_light.value} -> {after.traffic_light.value}]",
            f"  Max ad spend: {format_ils(before.max_ad_spend)} "
            f"-> {format_ils(after.max_ad_spend)}",
            f"  Minimum ROAS: {format_roas(before.min_roas)} "
            f"-> {format_roas(after.min_roas)}",
            "",
            render_analysis(after),
        ]
    )
