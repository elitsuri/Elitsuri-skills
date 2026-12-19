"""Markdown reports for InvoiceDesk Pro (SPEC section 6).

All functions are pure reads over an :class:`InvoiceService` and
return Markdown strings.  Every piece of user-controlled text (client
names, descriptions, notes, references, ...) is Markdown-escaped so
links, images, tables, and raw HTML cannot be injected through stored
data.  System-generated values that are already constrained by domain
validation (document numbers, dates, statuses, currency codes) are
printed as-is.

Money is always grouped by currency; amounts in different currencies
are never summed together.
"""

from __future__ import annotations

from datetime import date

from .domain import validate_date, validate_int
from .errors import ValidationError
from .services import InvoiceService

__all__ = [
    "aging_report",
    "client_statement",
    "dashboard_report",
    "document_report",
    "dunning_report",
    "escape_markdown",
    "format_money",
    "revenue_report",
    "tax_report",
]

#: Characters that must be backslash-escaped in user-controlled text.
_ESCAPED_CHARS = set("\\`*_{}[]()#+-.!|<>")

_AGING_BUCKETS = ("current", "1-30", "31-60", "61-90", "91+")


def escape_markdown(text: object) -> str:
    """Escape user-controlled text for safe inclusion in Markdown.

    Newlines (and other line breaks) are flattened to a single space
    and every Markdown-significant character is backslash-escaped, so
    the result cannot create links, images, headings, tables, or raw
    HTML when rendered.
    """
    value = "" if text is None else str(text)
    flattened: list[str] = []
    pending_space = False
    for char in value:
        if char in "\r\n\t\v\f\u2028\u2029":
            pending_space = True
            continue
        if pending_space and flattened:
            flattened.append(" ")
        pending_space = False
        if char in _ESCAPED_CHARS:
            flattened.append("\\")
        flattened.append(char)
    return "".join(flattened)


def format_money(cents: int, currency: str) -> str:
    """Format integer cents, e.g. ``USD 1,234.56`` / ``-USD 1,234.56``."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer")
    if (
        not isinstance(currency, str)
        or len(currency) != 3
        or not currency.isalpha()
        or not currency.isupper()
        or not currency.isascii()
    ):
        raise ValidationError("currency must be a 3-letter uppercase code")
    sign = "-" if cents < 0 else ""
    absolute = abs(cents)
    return (
        f"{sign}{currency} {absolute // 100:,}.{absolute % 100:02d}"
    )


def _validate_today(today: str) -> str:
    return validate_date(today, "today")


def _validate_year(year: int) -> int:
    return validate_int(year, "year", min_value=1900, max_value=9999)


def _client_names(service: InvoiceService) -> dict[int, str]:
    return {
        client.id: client.name
        for client in service.store.list_clients()
    }


def _client_label(names: dict[int, str], client_id: int) -> str:
    name = names.get(client_id)
    if name is None:
        return f"Client {client_id}"
    return escape_markdown(name)


def _number_label(number: str) -> str:
    return number if number else "(draft)"


def _money_table(
    title: str, amounts: dict[str, int]
) -> list[str]:
    lines = [f"## {title}", ""]
    if not amounts:
        lines.extend(["None.", ""])
        return lines
    lines.extend(["| Currency | Amount |", "| --- | ---: |"])
    for currency in sorted(amounts):
        lines.append(
            f"| {currency} | "
            f"{format_money(amounts[currency], currency)} |"
        )
    lines.append("")
    return lines


def _days_overdue(due_date: str, today: str) -> int:
    """Whole days past due; zero when not (yet) overdue or undated."""
    if not due_date:
        return 0
    delta = (date.fromisoformat(today) - date.fromisoformat(due_date)).days
    return max(0, delta)


def _aging_bucket(days_overdue: int) -> str:
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1-30"
    if days_overdue <= 60:
        return "31-60"
    if days_overdue <= 90:
        return "61-90"
    return "91+"


def _dunning_stage(days_overdue: int) -> str:
    if days_overdue <= 7:
        return "gentle reminder"
    if days_overdue <= 30:
        return "firm reminder"
    return "final notice"


def _open_invoice_views(service: InvoiceService, today: str):
    """Summaries of issued invoices that still have a balance."""
    views = []
    for invoice in service.store.list_documents(
        kind="invoice", status="issued"
    ):
        view = service.summary(invoice.id, today)
        if view.balance_cents > 0:
            views.append(view)
    return views


# ----------------------------------------------------------------------
# Reports
# ----------------------------------------------------------------------


def dashboard_report(service: InvoiceService, today: str) -> str:
    """Headline counts and per-currency money totals."""
    today = _validate_today(today)
    data = service.dashboard(today)
    lines = [
        "# Dashboard",
        "",
        f"As of {today}.",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Clients | {data['clients']} |",
        f"| Catalog items | {data['items']} |",
        f"| Open quotes | {data['open_quotes']} |",
        f"| Issued invoices | {data['issued_invoices']} |",
        f"| Draft documents | {data['draft_count']} |",
        f"| Active recurring templates | {data['active_templates']} |",
        f"| Overdue invoices | {data['overdue_count']} |",
        "",
    ]
    lines.extend(
        _money_table(
            "Outstanding by currency", data["outstanding_by_currency"]
        )
    )
    lines.extend(
        _money_table("Overdue by currency", data["overdue_by_currency"])
    )
    lines.extend(
        _money_table(
            "Paid this month by currency",
            data["paid_this_month_by_currency"],
        )
    )
    return "\n".join(lines).rstrip() + "\n"


def aging_report(service: InvoiceService, today: str) -> str:
    """Receivables aging: current, 1-30, 31-60, 61-90, and 91+ days."""
    today = _validate_today(today)
    names = _client_names(service)
    views = _open_invoice_views(service, today)

    totals: dict[str, dict[str, int]] = {}
    rows = []
    for view in views:
        document = view.document
        days = _days_overdue(document.due_date, today)
        bucket = _aging_bucket(days)
        per_currency = totals.setdefault(
            document.currency, {name: 0 for name in _AGING_BUCKETS}
        )
        per_currency[bucket] += view.balance_cents
        rows.append((document.currency, document.due_date or "9999-12-31",
                     document.number, view, days, bucket))
    rows.sort(key=lambda row: (row[0], row[1], row[2]))

    lines = ["# Receivables aging", "", f"As of {today}.", ""]
    lines.append("## Totals by currency")
    lines.append("")
    if not totals:
        lines.extend(["No outstanding invoices.", ""])
    else:
        lines.append(
            "| Currency | Current | 1-30 | 31-60 | 61-90 | 91+ | Total |"
        )
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for currency in sorted(totals):
            buckets = totals[currency]
            total = sum(buckets.values())
            cells = " | ".join(
                format_money(buckets[name], currency)
                for name in _AGING_BUCKETS
            )
            lines.append(
                f"| {currency} | {cells} | "
                f"{format_money(total, currency)} |"
            )
        lines.append("")

    lines.append("## Invoices")
    lines.append("")
    if not rows:
        lines.extend(["No outstanding invoices.", ""])
    else:
        lines.append(
            "| Number | Client | Due | Days overdue | Bucket | "
            "Balance |"
        )
        lines.append("| --- | --- | --- | ---: | --- | ---: |")
        for _currency, _due, _number, view, days, bucket in rows:
            document = view.document
            lines.append(
                f"| {_number_label(document.number)} | "
                f"{_client_label(names, document.client_id)} | "
                f"{document.due_date or '-'} | {days} | {bucket} | "
                f"{format_money(view.balance_cents, document.currency)} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def dunning_report(service: InvoiceService, today: str) -> str:
    """Overdue invoices with a suggested reminder stage.

    This is a report only; it sends nothing.
    """
    today = _validate_today(today)
    names = _client_names(service)
    rows = []
    for view in _open_invoice_views(service, today):
        days = _days_overdue(view.document.due_date, today)
        if days > 0:
            rows.append((days, view))
    rows.sort(key=lambda row: (-row[0], row[1].document.number))

    lines = [
        "# Dunning report",
        "",
        f"As of {today}. Report only; nothing has been sent.",
        "",
    ]
    if not rows:
        lines.extend(["No overdue invoices.", ""])
        return "\n".join(lines).rstrip() + "\n"
    lines.append(
        "| Number | Client | Due | Days overdue | Balance | "
        "Suggested stage |"
    )
    lines.append("| --- | --- | --- | ---: | ---: | --- |")
    for days, view in rows:
        document = view.document
        lines.append(
            f"| {_number_label(document.number)} | "
            f"{_client_label(names, document.client_id)} | "
            f"{document.due_date} | {days} | "
            f"{format_money(view.balance_cents, document.currency)} | "
            f"{_dunning_stage(days)} |"
        )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def revenue_report(service: InvoiceService, year: int) -> str:
    """Per month and currency: invoiced (net of credits), paid.

    Invoiced amounts are recognised in the month of the invoice or
    credit-note issue date; payments in the month they were received.
    Currencies are never summed together.
    """
    year = _validate_year(year)
    invoiced: dict[tuple[str, str], int] = {}
    for kind, sign in (("invoice", 1), ("credit_note", -1)):
        for document in service.store.list_documents(
            kind=kind, status="issued"
        ):
            if not document.issue_date.startswith(f"{year:04d}-"):
                continue
            gross = sum(
                line.gross_cents
                for line in service.store.get_lines(document.id)
            )
            key = (document.issue_date[:7], document.currency)
            invoiced[key] = invoiced.get(key, 0) + sign * gross

    payments: dict[tuple[str, str], int] = {}
    for invoice in service.store.list_documents(kind="invoice"):
        for payment in service.store.list_payments(invoice.id):
            if not payment.paid_on.startswith(f"{year:04d}-"):
                continue
            key = (payment.paid_on[:7], invoice.currency)
            payments[key] = payments.get(key, 0) + payment.amount_cents

    keys = sorted(set(invoiced) | set(payments))
    lines = [f"# Revenue {year}", ""]
    if not keys:
        lines.extend(["No revenue activity in this year.", ""])
        return "\n".join(lines).rstrip() + "\n"
    lines.append(
        "| Month | Currency | Invoiced (net of credits) | "
        "Payments received |"
    )
    lines.append("| --- | --- | ---: | ---: |")
    for month, currency in keys:
        lines.append(
            f"| {month} | {currency} | "
            f"{format_money(invoiced.get((month, currency), 0), currency)}"
            f" | "
            f"{format_money(payments.get((month, currency), 0), currency)}"
            " |"
        )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def tax_report(service: InvoiceService, year: int) -> str:
    """Per month and currency: net, tax, and gross, net of credits."""
    year = _validate_year(year)
    totals: dict[tuple[str, str], list[int]] = {}
    for kind, sign in (("invoice", 1), ("credit_note", -1)):
        for document in service.store.list_documents(
            kind=kind, status="issued"
        ):
            if not document.issue_date.startswith(f"{year:04d}-"):
                continue
            entry = totals.setdefault(
                (document.issue_date[:7], document.currency), [0, 0, 0]
            )
            for line in service.store.get_lines(document.id):
                entry[0] += sign * line.net_cents
                entry[1] += sign * line.tax_cents
                entry[2] += sign * line.gross_cents

    lines = [f"# Tax {year}", ""]
    if not totals:
        lines.extend(["No taxable activity in this year.", ""])
        return "\n".join(lines).rstrip() + "\n"
    lines.append("| Month | Currency | Net | Tax | Gross |")
    lines.append("| --- | --- | ---: | ---: | ---: |")
    for month, currency in sorted(totals):
        net, tax, gross = totals[(month, currency)]
        lines.append(
            f"| {month} | {currency} | {format_money(net, currency)} | "
            f"{format_money(tax, currency)} | "
            f"{format_money(gross, currency)} |"
        )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def client_statement(
    service: InvoiceService, client_id: int, today: str
) -> str:
    """Documents, payments, and balances for one client."""
    today = _validate_today(today)
    client = service.store.get_client(client_id)  # raises NotFoundError
    documents = sorted(
        service.store.list_documents(client_id=client_id),
        key=lambda doc: (doc.issue_date or "9999-12-31", doc.id),
    )

    lines = [
        f"# Statement: {escape_markdown(client.name)}",
        "",
        f"As of {today}.",
        "",
    ]
    if client.email:
        lines.append(f"Email: {escape_markdown(client.email)}")
    if client.tax_id:
        lines.append(f"Tax ID: {escape_markdown(client.tax_id)}")
    if client.email or client.tax_id:
        lines.append("")

    lines.extend(["## Documents", ""])
    if not documents:
        lines.extend(["No documents.", ""])
    else:
        lines.append(
            "| Number | Kind | Status | Issued | Due | Gross | Paid | "
            "Credited | Balance |"
        )
        lines.append(
            "| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: |"
        )
        for document in documents:
            view = service.summary(document.id, today)
            currency = document.currency
            lines.append(
                f"| {_number_label(document.number)} | {document.kind} | "
                f"{view.derived_status} | {document.issue_date or '-'} | "
                f"{document.due_date or '-'} | "
                f"{format_money(view.gross_cents, currency)} | "
                f"{format_money(view.paid_cents, currency)} | "
                f"{format_money(view.credited_cents, currency)} | "
                f"{format_money(view.balance_cents, currency)} |"
            )
        lines.append("")

    payment_rows = []
    outstanding: dict[str, int] = {}
    paid_totals: dict[str, int] = {}
    for document in documents:
        if document.kind != "invoice":
            continue
        view = service.summary(document.id, today)
        if document.status == "issued" and view.balance_cents > 0:
            outstanding[document.currency] = (
                outstanding.get(document.currency, 0) + view.balance_cents
            )
        for payment in service.store.list_payments(document.id):
            payment_rows.append((payment.paid_on, payment.id, document,
                                 payment))
            paid_totals[document.currency] = (
                paid_totals.get(document.currency, 0)
                + payment.amount_cents
            )
    payment_rows.sort(key=lambda row: (row[0], row[1]))

    lines.extend(["## Payments", ""])
    if not payment_rows:
        lines.extend(["No payments.", ""])
    else:
        lines.append(
            "| Date | Invoice | Method | Reference | Amount |"
        )
        lines.append("| --- | --- | --- | --- | ---: |")
        for _paid_on, _pid, document, payment in payment_rows:
            lines.append(
                f"| {payment.paid_on} | "
                f"{_number_label(document.number)} | {payment.method} | "
                f"{escape_markdown(payment.reference)} | "
                f"{format_money(payment.amount_cents, document.currency)}"
                " |"
            )
        lines.append("")

    lines.extend(_money_table("Outstanding", outstanding))
    lines.extend(_money_table("Total paid", paid_totals))
    return "\n".join(lines).rstrip() + "\n"


def _format_bps(bps: int) -> str:
    return f"{bps // 100}.{bps % 100:02d}%"


_KIND_TITLES = {
    "quote": "Quote",
    "invoice": "Invoice",
    "credit_note": "Credit note",
}


def document_report(
    service: InvoiceService, document_id: int, today: str
) -> str:
    """Printable single-document view with lines and totals."""
    today = _validate_today(today)
    view = service.summary(document_id, today)  # raises NotFoundError
    document = view.document
    names = _client_names(service)
    currency = document.currency
    title = _KIND_TITLES.get(document.kind, document.kind)

    lines = [
        f"# {title} {_number_label(document.number)}",
        "",
        f"Client: {_client_label(names, document.client_id)}",
        f"Status: {view.derived_status}",
        f"Currency: {currency}",
    ]
    if document.issue_date:
        lines.append(f"Issued: {document.issue_date}")
    if document.due_date:
        lines.append(f"Due: {document.due_date}")
    if document.valid_until:
        lines.append(f"Valid until: {document.valid_until}")
    if view.overdue:
        lines.append("Overdue: yes")
    lines.append("")

    lines.extend(["## Lines", ""])
    lines.append(
        "| # | Description | Qty | Unit price | Discount | Tax | Net | "
        "Tax amount | Gross |"
    )
    lines.append(
        "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    )
    for line in view.lines:
        lines.append(
            f"| {line.position + 1} | "
            f"{escape_markdown(line.description)} | {line.quantity} | "
            f"{format_money(line.unit_price_cents, currency)} | "
            f"{_format_bps(line.discount_bps)} | "
            f"{_format_bps(line.tax_bps)} | "
            f"{format_money(line.net_cents, currency)} | "
            f"{format_money(line.tax_cents, currency)} | "
            f"{format_money(line.gross_cents, currency)} |"
        )
    lines.append("")

    lines.extend(["## Totals", ""])
    lines.append(f"Net: {format_money(view.net_cents, currency)}")
    lines.append(f"Tax: {format_money(view.tax_cents, currency)}")
    lines.append(f"Gross: {format_money(view.gross_cents, currency)}")
    if document.kind == "invoice":
        lines.append(f"Paid: {format_money(view.paid_cents, currency)}")
        lines.append(
            f"Credited: {format_money(view.credited_cents, currency)}"
        )
        lines.append(
            f"Balance: {format_money(view.balance_cents, currency)}"
        )
    if document.notes:
        lines.extend(["", "## Notes", "", escape_markdown(document.notes)])
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"
