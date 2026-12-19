# RealtyDesk — Product Meeting Notes

## Context
TITAN Software Labs product line: focused, local-first, standard-library-only
tools for small businesses, each with CLI + Hebrew RTL web UI, CSV in/out,
demo data, and an extensive test suite. RealtyDesk applies that pattern to
Israeli real-estate agents.

## Decisions
1. **Matching computed on read**, not stored: always consistent after price
   or status changes; trivially fast at solo-agent scale.
2. **Hard rules + explainable score**: an agent must be able to say why a
   property fits. Warnings cover near-misses (up to 5% over budget, wrong
   area) instead of silently hiding or silently including them.
3. **Requirements are hard, features are descriptive**: if a client demands
   parking and an elevator, a property without them is not a match.
4. **WhatsApp text only, never auto-send**: avoids spam/account risk and
   keeps the agent in control; owner phone never leaks into client text.
5. **Pipeline statuses fixed** (`new/in_talks/viewed/negotiating/closed`)
   to keep the dashboard and call-back ordering meaningful.
6. **Demo data clearly fictional** (example-marked names, 050-0000xxx).
7. **Token-protected local web UI** reusing the sibling-product security
   pattern (CSRF, host allowlist, throttling, security headers).

## Alternatives considered
- Stored match table with invalidation: rejected, needless complexity.
- Free-text requirements parsing: rejected, structured features are
  matchable and translatable.
- Cloud/multi-user: out of scope for this product tier.

## Open questions / future
- Photo attachments per property; viewing appointments calendar.
- Price-drop alerts when a property is edited into a client's budget.
- Multi-agent shared database with per-agent ownership.
- Import templates for common spreadsheet layouts.

## Risks
- Agents may expect portal integrations; positioning must stay "your own
  client/property book, matched instantly, fully private".
