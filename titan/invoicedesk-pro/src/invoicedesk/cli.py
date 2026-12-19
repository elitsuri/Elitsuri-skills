"""Command-line interface for InvoiceDesk Pro.

The CLI is a thin adapter over the domain, store, service, report, CSV,
and web layers described in ``docs/SPEC.md`` (section 9).  It contains no
business rules of its own beyond argument parsing and presentation.

Exit codes:
    0  success
    1  domain / store / runtime error (message prefixed with ``Error:``)
    2  usage error: bad arguments or a malformed ``--line`` value
       (message prefixed with ``Error:``)

No tracebacks are ever shown to the user.  The web token is read only
from the ``INVOICEDESK_TOKEN`` environment variable; there is no
command-line flag for it, so it cannot leak into shell history or the
process list.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date

__all__ = ["main", "parse_line"]

_DEFAULT_DB = "invoicedesk.db"
_TOKEN_ENV = "INVOICEDESK_TOKEN"
_MIN_TOKEN_LENGTH = 16
_INT_RE = re.compile(r"^[0-9]+$")


class _UsageError(Exception):
    """A command-line usage problem; reported with exit code 2."""


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that raises instead of printing and exiting.

    This lets :func:`main` own the ``Error:`` prefix and the exit code,
    and lets tests call ``main`` without catching ``SystemExit`` for
    ordinary usage errors.
    """

    def error(self, message: str) -> None:  # noqa: D102 - argparse hook
        raise _UsageError(message)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def parse_line(raw: str):
    """Parse one ``--line`` value into a ``LineInput``.

    Format: ``description|quantity|unit_price_cents[|discount_bps[|tax_bps]]``

    Parsing is strict: exactly 3 to 5 pipe-separated fields, a non-empty
    description, and unsigned decimal integers only (no signs, decimals,
    or embedded spaces).  Range checking (for example quantity >= 1 and
    basis points <= 10000) is left to the domain layer, whose
    ``ValidationError`` is reported as a domain error.  A structurally
    malformed line raises :class:`_UsageError` (exit code 2).
    """
    from .domain import LineInput

    if not isinstance(raw, str):
        raise _UsageError("--line value must be text")
    parts = raw.split("|")
    if not 3 <= len(parts) <= 5:
        raise _UsageError(
            "invalid --line %r: expected "
            "'description|quantity|unit_price_cents[|discount_bps[|tax_bps]]'"
            % raw
        )
    description = parts[0].strip()
    if not description:
        raise _UsageError("invalid --line %r: description is empty" % raw)
    numbers: list[int] = []
    names = ("quantity", "unit_price_cents", "discount_bps", "tax_bps")
    for name, value in zip(names, parts[1:]):
        text = value.strip()
        if not _INT_RE.match(text) or len(text) > 18:
            raise _UsageError(
                "invalid --line %r: %s must be a non-negative integer, "
                "got %r" % (raw, name, value)
            )
        numbers.append(int(text))
    while len(numbers) < 4:
        numbers.append(0)
    quantity, unit_price_cents, discount_bps, tax_bps = numbers
    return LineInput(
        description=description,
        quantity=quantity,
        unit_price_cents=unit_price_cents,
        discount_bps=discount_bps,
        tax_bps=tax_bps,
    )


def _parse_lines(raw_lines: list[str] | None):
    if not raw_lines:
        raise _UsageError("at least one --line is required")
    return [parse_line(raw) for raw in raw_lines]


def _db_parent() -> argparse.ArgumentParser:
    """Parent parser carrying the global ``--db`` option.

    ``--db`` is a real argparse option on the top-level parser and on
    every subcommand parser, so it may appear before or after the
    subcommand but can never hijack another option's value: in
    ``client add --name --db x`` argparse reports that ``--name``
    needs a value instead of silently treating ``x`` as the database
    path (use ``--name=--db`` for a value that literally starts with
    dashes).  ``default=argparse.SUPPRESS`` keeps a ``--db`` given at
    one level from being overwritten by the default at another, and
    ``--`` ends option parsing as usual.
    """
    parent = _Parser(add_help=False)
    parent.add_argument(
        "--db",
        default=argparse.SUPPRESS,
        metavar="PATH",
        help="database file (default: %s)" % _DEFAULT_DB,
    )
    return parent


def _today() -> str:
    return date.today().isoformat()


# ---------------------------------------------------------------------------
# Presentation helpers
# ---------------------------------------------------------------------------


def _money(cents: int, currency: str) -> str:
    """Format money via the reports layer, with a local fallback."""
    try:
        from .reports import format_money

        return format_money(cents, currency)
    except Exception:
        sign = "-" if cents < 0 else ""
        absolute = abs(cents)
        return "%s%s %d.%02d" % (sign, currency, absolute // 100, absolute % 100)


def _print_mapping(mapping) -> None:
    for key in sorted(mapping, key=str):
        value = mapping[key]
        if isinstance(value, dict):
            if not value:
                print("%s: (none)" % key)
            for sub_key in sorted(value, key=str):
                print("%s[%s]: %s" % (key, sub_key, value[sub_key]))
        else:
            print("%s: %s" % (key, value))


def _print_document(service, document, today: str) -> None:
    summary = service.summary(document.id, today)
    doc = summary.document
    print("id: %s" % doc.id)
    print("kind: %s" % doc.kind)
    print("number: %s" % (doc.number or "(draft)"))
    print("status: %s" % summary.derived_status)
    print("client_id: %s" % doc.client_id)
    print("currency: %s" % doc.currency)
    if doc.issue_date:
        print("issue_date: %s" % doc.issue_date)
    if doc.due_date:
        print("due_date: %s" % doc.due_date)
    if doc.valid_until:
        print("valid_until: %s" % doc.valid_until)
    if doc.source_document_id is not None:
        print("source_document_id: %s" % doc.source_document_id)
    for line in summary.lines:
        print(
            "line: %s | qty %s | unit_price_cents %s | discount_bps %s | "
            "tax_bps %s | net_cents %s | tax_cents %s | gross_cents %s"
            % (
                line.description,
                line.quantity,
                line.unit_price_cents,
                line.discount_bps,
                line.tax_bps,
                line.net_cents,
                line.tax_cents,
                line.gross_cents,
            )
        )
    print("net_cents: %s" % summary.net_cents)
    print("tax_cents: %s" % summary.tax_cents)
    print("gross_cents: %s" % summary.gross_cents)
    print("paid_cents: %s" % summary.paid_cents)
    print("credited_cents: %s" % summary.credited_cents)
    print("balance_cents: %s" % summary.balance_cents)
    print("net: %s" % _money(summary.net_cents, doc.currency))
    print("tax: %s" % _money(summary.tax_cents, doc.currency))
    print("gross: %s" % _money(summary.gross_cents, doc.currency))
    print("paid: %s" % _money(summary.paid_cents, doc.currency))
    print("balance: %s" % _money(summary.balance_cents, doc.currency))
    print("overdue: %s" % ("yes" if summary.overdue else "no"))


def _document_or_fetch(service, store, result, document_id: int):
    """Return a document from a service call, refetching if it gave None."""
    if result is not None:
        return result
    return store.get_document(document_id)


# ---------------------------------------------------------------------------
# Parser construction
# ---------------------------------------------------------------------------


def _add_line_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--line",
        action="append",
        required=True,
        metavar="DESC|QTY|UNIT_PRICE_CENTS[|DISCOUNT_BPS[|TAX_BPS]]",
        help="document line; repeat for multiple lines",
    )


def _build_parser() -> argparse.ArgumentParser:
    common = _db_parent()

    def add_cmd(subparsers, name, **kwargs):
        kwargs.setdefault("parents", [common])
        return subparsers.add_parser(name, **kwargs)

    parser = _Parser(
        parents=[common],
        prog="invoicedesk",
        description=(
            "InvoiceDesk Pro: quotes, invoices, credit notes, payments, "
            "recurring templates, reports, and CSV import/export. "
            "Global option: --db PATH (default: invoicedesk.db), accepted "
            "before or after the subcommand; a value that starts with "
            "dashes needs the --option=value form. Money is integer cents; "
            "rates are basis points (10000 = 100%%)."
        ),
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    add_cmd(sub, "init", help="create the database schema if absent")
    add_cmd(sub, "seed-demo", help="load fictional, labelled demo data")
    add_cmd(sub, "dashboard", help="show headline counts and balances")

    # -- clients ---------------------------------------------------------
    client = add_cmd(sub, "client", help="manage clients")
    client_sub = client.add_subparsers(dest="client_command", metavar="COMMAND")
    p = add_cmd(client_sub, "add", help="add a client")
    p.add_argument("--name", required=True)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--address", default="")
    p.add_argument("--tax-id", default="")
    p.add_argument("--payment-terms-days", type=int, default=30)
    p.add_argument("--notes", default="")
    add_cmd(client_sub, "list", help="list clients")
    p = add_cmd(client_sub, "show", help="show one client")
    p.add_argument("id", type=int)
    p = add_cmd(client_sub, "delete", help="delete a client")
    p.add_argument("id", type=int)

    # -- catalog items ---------------------------------------------------
    item = add_cmd(sub, "item", help="manage catalog items")
    item_sub = item.add_subparsers(dest="item_command", metavar="COMMAND")
    p = add_cmd(item_sub, "add", help="add a catalog item")
    p.add_argument("--sku", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--unit-price-cents", type=int, required=True)
    p.add_argument("--tax-bps", type=int, default=0)
    p.add_argument("--inactive", action="store_true",
                   help="create the item inactive")
    p = add_cmd(item_sub, "list", help="list catalog items")
    p.add_argument("--active-only", action="store_true")
    p = add_cmd(item_sub, "delete", help="delete a catalog item")
    p.add_argument("id", type=int)

    # -- quotes ----------------------------------------------------------
    quote = add_cmd(sub, "quote", help="manage quotes")
    quote_sub = quote.add_subparsers(dest="quote_command", metavar="COMMAND")
    p = add_cmd(quote_sub, "create", help="create a draft quote")
    p.add_argument("--client-id", type=int, required=True)
    p.add_argument("--currency", default="USD")
    p.add_argument("--valid-until", default="")
    p.add_argument("--notes", default="")
    _add_line_argument(p)
    for name, help_text in (
        ("send", "send a draft quote (allocates its number)"),
        ("accept", "accept a sent quote"),
        ("reject", "reject a sent quote"),
        ("convert", "convert a quote into a new draft invoice"),
    ):
        p = add_cmd(quote_sub, name, help=help_text)
        p.add_argument("id", type=int)
    add_cmd(
        quote_sub, "expire",
        help="expire sent quotes whose valid-until date has passed",
    )

    # -- invoices --------------------------------------------------------
    invoice = add_cmd(sub, "invoice", help="manage invoices")
    invoice_sub = invoice.add_subparsers(dest="invoice_command",
                                         metavar="COMMAND")
    p = add_cmd(invoice_sub, "create", help="create a draft invoice")
    p.add_argument("--client-id", type=int, required=True)
    p.add_argument("--currency", default="USD")
    p.add_argument("--due-date", default="")
    p.add_argument("--notes", default="")
    _add_line_argument(p)
    p = add_cmd(invoice_sub, "issue", help="issue a draft invoice")
    p.add_argument("id", type=int)
    p.add_argument("--due-date", default=None)
    p = add_cmd(invoice_sub, "void", help="void an issued invoice")
    p.add_argument("id", type=int)
    p = add_cmd(invoice_sub, "list", help="list invoices")
    p.add_argument("--status", default=None)
    p.add_argument("--client-id", type=int, default=None)
    p = add_cmd(invoice_sub, "show", help="show one invoice with totals")
    p.add_argument("id", type=int)

    # -- credit notes ----------------------------------------------------
    credit = add_cmd(sub, "credit", help="manage credit notes")
    credit_sub = credit.add_subparsers(dest="credit_command", metavar="COMMAND")
    p = add_cmd(credit_sub, "create", help="create a draft credit note")
    p.add_argument("--client-id", type=int, required=True)
    p.add_argument("--source-document-id", "--invoice-id", type=int,
                   required=True, dest="source_document_id",
                   help="id of the issued invoice being credited")
    p.add_argument("--currency", default=None,
                   help="defaults to the source invoice currency")
    p.add_argument("--notes", default="")
    _add_line_argument(p)
    for name, help_text in (
        ("issue", "issue a draft credit note"),
        ("void", "void an issued credit note"),
    ):
        p = add_cmd(credit_sub, name, help=help_text)
        p.add_argument("id", type=int)

    # -- payments --------------------------------------------------------
    p = add_cmd(sub, "pay", help="record a payment against an invoice")
    p.add_argument("invoice_id", type=int)
    p.add_argument("--amount-cents", type=int, required=True)
    p.add_argument(
        "--method",
        default="bank_transfer",
        choices=["cash", "card", "bank_transfer", "check", "other"],
    )
    p.add_argument("--paid-on", default=None,
                   help="ISO date YYYY-MM-DD (default: today)")
    p.add_argument("--reference", default="")
    p = add_cmd(sub, "payments", help="list payments for an invoice")
    p.add_argument("invoice_id", type=int)

    # -- recurring templates ---------------------------------------------
    template = add_cmd(sub, "template", help="manage recurring templates")
    template_sub = template.add_subparsers(dest="template_command",
                                           metavar="COMMAND")
    p = add_cmd(template_sub, "create", help="create a recurring template")
    p.add_argument("--client-id", type=int, required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--frequency", required=True,
                   choices=["weekly", "monthly"])
    p.add_argument("--next-run", required=True, help="ISO date YYYY-MM-DD")
    p.add_argument("--currency", default="USD")
    p.add_argument("--payment-terms-days", type=int, default=30)
    p.add_argument("--notes", default="")
    _add_line_argument(p)
    p = add_cmd(template_sub, "list", help="list recurring templates")
    p.add_argument("--active-only", action="store_true")
    add_cmd(template_sub, 
        "generate",
        help="generate due draft invoices from active templates",
    )

    # -- reports ---------------------------------------------------------
    report = add_cmd(sub, "report", help="print a Markdown report")
    report_sub = report.add_subparsers(dest="report_command", metavar="COMMAND")
    add_cmd(report_sub, "dashboard", help="dashboard report")
    add_cmd(report_sub, "aging", help="receivables aging report")
    add_cmd(report_sub, "dunning", help="overdue / dunning report")
    for name, help_text in (
        ("revenue", "revenue by month for a year"),
        ("tax", "tax summary by month for a year"),
    ):
        p = add_cmd(report_sub, name, help=help_text)
        p.add_argument("--year", type=int, default=None,
                       help="four-digit year (default: current year)")
    p = add_cmd(report_sub, "statement", help="statement for one client")
    p.add_argument("client_id", type=int)
    p = add_cmd(report_sub, "document", help="printable document view")
    p.add_argument("document_id", type=int)

    # -- CSV -------------------------------------------------------------
    export = add_cmd(sub, "export", help="export CSV")
    export_sub = export.add_subparsers(dest="export_command", metavar="COMMAND")
    for name in ("clients", "items", "invoices"):
        p = add_cmd(export_sub, name, help="export %s as CSV" % name)
        p.add_argument("--output", default=None,
                       help="write to this file instead of stdout")
    import_cmd = add_cmd(sub, "import", help="import CSV")
    import_sub = import_cmd.add_subparsers(dest="import_command",
                                           metavar="COMMAND")
    for name in ("clients", "items"):
        p = add_cmd(import_sub, name, help="import %s from a CSV file" % name)
        p.add_argument("path", help="CSV file to read ('-' for stdin)")

    # -- web -------------------------------------------------------------
    p = add_cmd(sub, 
        "serve",
        help="serve the web UI (token from INVOICEDESK_TOKEN only)",
    )
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)

    return parser


# ---------------------------------------------------------------------------
# Command implementations
# ---------------------------------------------------------------------------


def _open_store(db_path: str):
    from .store import Store

    opener = getattr(Store, "open", None)
    if callable(opener):
        return opener(db_path)
    return Store(db_path)


def _require_subcommand(value, parent: str) -> None:
    if not value:
        raise _UsageError(
            "%s requires a subcommand (see 'invoicedesk %s --help')"
            % (parent, parent)
        )


def _run(args: argparse.Namespace, db_path: str) -> int:
    from .domain import CatalogItem, Client, RecurringTemplate
    from .services import InvoiceService

    today = _today()
    command = args.command
    if not command:
        raise _UsageError("a command is required (see 'invoicedesk --help')")

    # Validate the serve token before touching the database, so a missing
    # or short token fails cleanly and immediately.
    token = ""
    if command == "serve":
        token = os.environ.get(_TOKEN_ENV, "")
        if len(token) < _MIN_TOKEN_LENGTH:
            raise _UsageError(
                "%s environment variable must be set to a token of at "
                "least %d characters" % (_TOKEN_ENV, _MIN_TOKEN_LENGTH)
            )
        if not 1 <= args.port <= 65535:
            raise _UsageError("--port must be between 1 and 65535")

    store = _open_store(db_path)
    try:
        service = InvoiceService(store)

        if command == "init":
            print("Initialized database at %s" % db_path)
            return 0

        if command == "seed-demo":
            result = service.seed_demo(today)
            print("Demo data seeded (fictional, labelled demo data).")
            if isinstance(result, dict):
                _print_mapping(result)
            return 0

        if command == "dashboard":
            _print_mapping(service.dashboard(today))
            return 0

        if command == "client":
            _require_subcommand(args.client_command, "client")
            if args.client_command == "add":
                client = store.add_client(Client(
                    id=None,
                    name=args.name,
                    email=args.email,
                    phone=args.phone,
                    address=args.address,
                    tax_id=args.tax_id,
                    payment_terms_days=args.payment_terms_days,
                    notes=args.notes,
                ))
                print("Client %s created: %s" % (client.id, client.name))
                return 0
            if args.client_command == "list":
                for client in store.list_clients():
                    print("%s | %s | %s | payment_terms_days %s" % (
                        client.id, client.name, client.email or "-",
                        client.payment_terms_days))
                return 0
            if args.client_command == "show":
                client = store.get_client(args.id)
                print("id: %s" % client.id)
                print("name: %s" % client.name)
                print("email: %s" % client.email)
                print("phone: %s" % client.phone)
                print("address: %s" % client.address)
                print("tax_id: %s" % client.tax_id)
                print("payment_terms_days: %s" % client.payment_terms_days)
                print("notes: %s" % client.notes)
                return 0
            if args.client_command == "delete":
                store.delete_client(args.id)
                print("Client %s deleted." % args.id)
                return 0

        if command == "item":
            _require_subcommand(args.item_command, "item")
            if args.item_command == "add":
                item = store.add_item(CatalogItem(
                    id=None,
                    sku=args.sku,
                    name=args.name,
                    unit_price_cents=args.unit_price_cents,
                    tax_bps=args.tax_bps,
                    active=not args.inactive,
                ))
                print("Item %s created: %s %s" % (item.id, item.sku, item.name))
                return 0
            if args.item_command == "list":
                for item in store.list_items(active_only=args.active_only):
                    print("%s | %s | %s | unit_price_cents %s | tax_bps %s | "
                          "active %s" % (
                              item.id, item.sku, item.name,
                              item.unit_price_cents, item.tax_bps,
                              "yes" if item.active else "no"))
                return 0
            if args.item_command == "delete":
                store.delete_item(args.id)
                print("Item %s deleted." % args.id)
                return 0

        if command == "quote":
            _require_subcommand(args.quote_command, "quote")
            if args.quote_command == "create":
                document = service.create_document(
                    "quote",
                    args.client_id,
                    _parse_lines(args.line),
                    currency=args.currency,
                    valid_until=args.valid_until,
                    notes=args.notes,
                )
                print("Quote %s created (draft)." % document.id)
                _print_document(service, document, today)
                return 0
            if args.quote_command == "send":
                document = _document_or_fetch(
                    service, store, service.send_quote(args.id, today), args.id)
                print("Quote %s sent: %s" % (document.id, document.number))
                return 0
            if args.quote_command == "accept":
                document = _document_or_fetch(
                    service, store, service.accept_quote(args.id), args.id)
                print("Quote %s accepted: %s" % (document.id, document.number))
                return 0
            if args.quote_command == "reject":
                document = _document_or_fetch(
                    service, store, service.reject_quote(args.id), args.id)
                print("Quote %s rejected: %s" % (document.id, document.number))
                return 0
            if args.quote_command == "expire":
                count = service.expire_quotes(today)
                print("expired_count: %s" % count)
                return 0
            if args.quote_command == "convert":
                document = service.convert_quote(args.id, today)
                print("Quote %s converted to draft invoice %s."
                      % (args.id, document.id))
                _print_document(service, document, today)
                return 0

        if command == "invoice":
            _require_subcommand(args.invoice_command, "invoice")
            if args.invoice_command == "create":
                document = service.create_document(
                    "invoice",
                    args.client_id,
                    _parse_lines(args.line),
                    currency=args.currency,
                    due_date=args.due_date,
                    notes=args.notes,
                )
                print("Invoice %s created (draft)." % document.id)
                _print_document(service, document, today)
                return 0
            if args.invoice_command == "issue":
                if args.due_date is not None:
                    result = service.issue_invoice(
                        args.id, today, due_date=args.due_date)
                else:
                    result = service.issue_invoice(args.id, today)
                document = _document_or_fetch(service, store, result, args.id)
                print("Invoice %s issued: %s due %s" % (
                    document.id, document.number, document.due_date))
                _print_document(service, document, today)
                return 0
            if args.invoice_command == "void":
                document = _document_or_fetch(
                    service, store, service.void_document(args.id), args.id)
                print("Invoice %s voided: %s" % (document.id, document.number))
                return 0
            if args.invoice_command == "list":
                documents = store.list_documents(
                    kind="invoice", status=args.status,
                    client_id=args.client_id)
                for document in documents:
                    summary = service.summary(document.id, today)
                    print("%s | %s | %s | client_id %s | %s | "
                          "gross_cents %s | balance_cents %s" % (
                              document.id, document.number or "(draft)",
                              summary.derived_status, document.client_id,
                              document.currency, summary.gross_cents,
                              summary.balance_cents))
                return 0
            if args.invoice_command == "show":
                _print_document(service, store.get_document(args.id), today)
                return 0

        if command == "credit":
            _require_subcommand(args.credit_command, "credit")
            if args.credit_command == "create":
                currency = args.currency
                if currency is None:
                    currency = store.get_document(
                        args.source_document_id).currency
                document = service.create_document(
                    "credit_note",
                    args.client_id,
                    _parse_lines(args.line),
                    currency=currency,
                    notes=args.notes,
                    source_document_id=args.source_document_id,
                )
                print("Credit note %s created (draft)." % document.id)
                _print_document(service, document, today)
                return 0
            if args.credit_command == "issue":
                document = _document_or_fetch(
                    service, store,
                    service.issue_credit_note(args.id, today), args.id)
                print("Credit note %s issued: %s"
                      % (document.id, document.number))
                _print_document(service, document, today)
                return 0
            if args.credit_command == "void":
                document = _document_or_fetch(
                    service, store, service.void_document(args.id), args.id)
                print("Credit note %s voided: %s"
                      % (document.id, document.number))
                return 0

        if command == "pay":
            payment = service.record_payment(
                args.invoice_id,
                args.amount_cents,
                args.method,
                args.paid_on or today,
                reference=args.reference,
            )
            summary = service.summary(args.invoice_id, today)
            print("Payment %s recorded for invoice %s: %s" % (
                payment.id, args.invoice_id,
                _money(payment.amount_cents, summary.document.currency)))
            print("paid_cents: %s" % summary.paid_cents)
            print("balance_cents: %s" % summary.balance_cents)
            print("status: %s" % summary.derived_status)
            return 0

        if command == "payments":
            store.get_document(args.invoice_id)  # raises if missing
            payments = store.list_payments(args.invoice_id)
            total = 0
            for payment in payments:
                total += payment.amount_cents
                print("%s | amount_cents %s | %s | %s | %s" % (
                    payment.id, payment.amount_cents, payment.method,
                    payment.paid_on, payment.reference or "-"))
            print("total_paid_cents: %s" % total)
            return 0

        if command == "template":
            _require_subcommand(args.template_command, "template")
            if args.template_command == "create":
                # Via the service so the line cap and client check
                # apply exactly as for documents.
                template = service.create_template(
                    args.client_id,
                    args.name,
                    args.frequency,
                    args.next_run,
                    _parse_lines(args.line),
                    currency=args.currency,
                    payment_terms_days=args.payment_terms_days,
                    notes=args.notes,
                )
                print("Template %s created: %s (%s, next run %s)" % (
                    template.id, template.name, template.frequency,
                    template.next_run))
                return 0
            if args.template_command == "list":
                for template in store.list_templates(
                        active_only=args.active_only):
                    print("%s | %s | client_id %s | %s | next_run %s | "
                          "active %s" % (
                              template.id, template.name, template.client_id,
                              template.frequency, template.next_run,
                              "yes" if template.active else "no"))
                return 0
            if args.template_command == "generate":
                generated = service.generate_due(today)
                for document in generated:
                    print("Generated draft invoice %s for client %s "
                          "(period %s)." % (
                              document.id, document.client_id,
                              document.period_start))
                print("generated_count: %s" % len(generated))
                return 0

        if command == "report":
            _require_subcommand(args.report_command, "report")
            from . import reports

            if args.report_command == "dashboard":
                text = reports.dashboard_report(service, today)
            elif args.report_command == "aging":
                text = reports.aging_report(service, today)
            elif args.report_command == "dunning":
                text = reports.dunning_report(service, today)
            elif args.report_command == "revenue":
                text = reports.revenue_report(
                    service, args.year or date.today().year)
            elif args.report_command == "tax":
                text = reports.tax_report(
                    service, args.year or date.today().year)
            elif args.report_command == "statement":
                text = reports.client_statement(
                    service, args.client_id, today)
            elif args.report_command == "document":
                text = reports.document_report(
                    service, args.document_id, today)
            else:  # pragma: no cover - argparse restricts choices
                raise _UsageError("unknown report %r" % args.report_command)
            sys.stdout.write(text if text.endswith("\n") else text + "\n")
            return 0

        if command == "export":
            _require_subcommand(args.export_command, "export")
            from . import io_csv

            if args.export_command == "clients":
                text = io_csv.export_clients(store)
            elif args.export_command == "items":
                text = io_csv.export_items(store)
            else:
                text = io_csv.export_invoices_csv(service, today)
            if isinstance(text, bytes):
                text = text.decode("utf-8")
            if args.output:
                with open(args.output, "w", encoding="utf-8",
                          newline="") as handle:
                    handle.write(text)
                print("Exported %s to %s." % (args.export_command, args.output))
            else:
                sys.stdout.write(text if text.endswith("\n") else text + "\n")
            return 0

        if command == "import":
            _require_subcommand(args.import_command, "import")
            from . import io_csv

            # Read at most one byte past the CSV size cap, so a huge
            # file or stream is rejected without being loaded whole.
            limit = io_csv.MAX_CSV_BYTES + 1
            if args.path == "-":
                buffer = getattr(sys.stdin, "buffer", None)
                if buffer is not None:
                    raw = buffer.read(limit)
                else:
                    raw = sys.stdin.read(limit).encode("utf-8")
            else:
                try:
                    with open(args.path, "rb") as handle:
                        raw = handle.read(limit)
                except FileNotFoundError:
                    raise _UsageError("import file not found: %s" % args.path)
            if len(raw) > io_csv.MAX_CSV_BYTES:
                from .errors import ValidationError

                raise ValidationError(
                    "CSV input exceeds the %d byte limit."
                    % io_csv.MAX_CSV_BYTES
                )
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise _UsageError("import input is not valid UTF-8")
            if args.import_command == "clients":
                result = io_csv.import_clients(store, text)
            else:
                result = io_csv.import_items(store, text)
            print("imported: %s" % result.imported)
            for error in result.errors:
                print("Error: %s" % error, file=sys.stderr)
            # Good rows are imported even when some rows fail; a non-zero
            # exit code still signals that the file was not fully clean.
            return 1 if result.errors else 0

        if command == "serve":
            from .web import serve

            # Set INVOICEDESK_SECURE_COOKIES=1 when a TLS reverse
            # proxy fronts the server, so session cookies carry the
            # Secure attribute.  Off by default so plain-HTTP
            # loopback login keeps working.
            secure_cookies = os.environ.get(
                "INVOICEDESK_SECURE_COOKIES", ""
            ).strip().lower() in ("1", "true", "yes", "on")
            print("Serving InvoiceDesk Pro on http://%s:%s "
                  "(Ctrl+C to stop)." % (args.host, args.port))
            try:
                serve(store, args.host, args.port, token,
                      secure_cookies=secure_cookies)
            except KeyboardInterrupt:
                print("Stopped.")
            return 0

        raise _UsageError("unknown command %r" % command)
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.  Returns the process exit code (0, 1, or 2)."""
    if argv is None:
        argv = sys.argv[1:]
    try:
        parser = _build_parser()
        args = parser.parse_args(list(argv))
        db_path = getattr(args, "db", _DEFAULT_DB)
        if not db_path:
            raise _UsageError("--db requires a non-empty path")
        return _run(args, db_path)
    except _UsageError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 2
    except SystemExit as exc:
        # argparse --help / --version style exits.
        code = exc.code
        return code if isinstance(code, int) else 0
    except BrokenPipeError:
        return 1
    except Exception as exc:  # domain, store, and runtime errors
        # Import here so a broken installation still reports cleanly.
        try:
            from .errors import InvoiceDeskError
        except Exception:
            InvoiceDeskError = ()  # type: ignore[assignment]
        if InvoiceDeskError and isinstance(exc, InvoiceDeskError):
            print("Error: %s" % exc, file=sys.stderr)
            return 1
        if isinstance(exc, (ValueError, OSError, ImportError)):
            print("Error: %s" % exc, file=sys.stderr)
            return 1
        print("Error: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
