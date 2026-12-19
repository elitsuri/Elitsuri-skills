# QuoteDesk - Build Meeting Notes

Attendees: TITAN product builder (solo build session).

## Decisions

- Scope v1: catalog, quote creation with exact VAT math, numbering,
  status tracking, reminders, dashboard/report, CSV, CLI + Hebrew
  RTL web UI, printable quote. No payments, sending, or invoicing.
- The document is labeled a price quote and explicitly not a tax
  invoice in the CLI, web UI, print view, PDF and docs - this is a
  legal-clarity requirement, not fine print.
- Money is `Decimal` end to end, stored as TEXT in SQLite; floats
  are rejected at the boundary. Discount applies before VAT;
  VAT-included pricing derives the split so net + VAT = total.
- Status model kept small: draft/sent/approved/rejected, approved
  terminal, rejected reopenable. Expiry is computed, not a status.
- PDF: stdlib-only ASCII summary; the Hebrew document is the HTML
  print view (browser save-as-PDF), because the built-in PDF font
  has no Hebrew glyphs and embedding a font is out of scope.
- Web auth follows the sibling TITAN pattern: mandatory env token,
  rotating HttpOnly session cookie, CSRF HMACs, Host allowlist,
  security headers, no request logging.
- Demo data is fictional (invented business, clients, dealer number)
  and seeding refuses a non-empty database.

## Risks / follow-ups

- Multi-user or cloud sync would need a real auth and storage
  redesign; out of scope for v1.
- A Hebrew-glyph PDF would need an embedded font; revisit if users
  ask, the HTML route covers printing today.
