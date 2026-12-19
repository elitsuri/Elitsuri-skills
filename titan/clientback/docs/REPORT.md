# ClientBack — Build Report

## Summary

ClientBack v1.0.0 is complete: a local win-back tool for hair
salons, cosmeticians, and nail studios. It tracks clients and
visits, computes each client's typical visit interval, produces a
daily "who to invite back today" list with ready-to-send Hebrew
WhatsApp message text (generated only, never auto-sent), tracks
birthdays, records marked-sent messages with dedup, and reports
returns, loyalty, and revenue by treatment. CLI plus token-protected
Hebrew RTL web UI. Python 3.11+ standard library only, single
SQLite file, no network.

## Delivered

- Source: `src/clientback/` — domain, store, services, reports,
  CSV I/O, CLI, web UI (8 modules).
- Tests: 182 unittest tests, all passing
  (`PYTHONPATH=src:tests python3 -m unittest discover -s tests`).
  Coverage areas: interval computation, overdue/lapsed logic,
  birthday windows incl. leap years, sent-message dedup/cooldown,
  return statistics, store CRUD/cascade/persistence, CLI commands
  and JSON output, CSV export/import round-trip and error rows,
  web auth/CSRF/host-allowlist/headers/escaping/form flows.
- Docs (English): README, PRD, SPEC, ARCHITECTURE, SECURITY,
  USER_GUIDE, MEETING, REPORT.
- Packaging: pyproject.toml, Dockerfile, Makefile, .gitignore,
  GitHub Actions CI (Python 3.11/3.12), examples/demo-data.json,
  Windows install/run/build-exe batch files and launcher in the
  upload package, plus a zip archive.

## Verification performed

- Full test suite: 182 tests OK.
- Manual smoke: init → seed-demo → dashboard (4 due, 3 birthdays,
  1 returned) → due list with Hebrew messages → birthdays →
  report (loyalty, revenue by treatment, 100% demo return rate).
- Packaged copy smoke-tested from the upload folder (seed +
  dashboard + due) before zipping.

## Notes and limits

- Message text is generated in Hebrew; documentation is English.
- A client needs at least two visits on different days before a
  rhythm exists; single-visit clients are never flagged.
- Return attribution is a 30-day window after a marked-sent
  message — a practical proxy, reported with its denominator.
- The web UI is single-operator local software; expose it beyond a
  trusted network only behind TLS with a strong token.

## Suggested listing

Price: $29 one-time. See the handoff report for listing copy.
