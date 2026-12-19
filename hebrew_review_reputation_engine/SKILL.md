---
name: hebrew_review_reputation_engine
description: Grow and protect a local business's Google/Facebook reviews in Hebrew — ethical review requests with a hard gate (no fake reviews, no incentives, no gating), 48-hour negative-review SLA, themed root-cause tracking and honest small-sample metrics.
---

# Hebrew Review & Reputation Engine

Use this skill when a local business (clinic, salon, garage, shop, studio)
wants more reviews, faster/better replies to reviews, or a monthly
reputation report. It is a sellable System Business service on its own and
a natural add-on after automation/website delivery. It complements the
proof vault (consented quotes for marketing) — this skill handles the
public review stream itself.

## The hard gate: what is never done

- No fake reviews, ever — not bought, not written by staff/family, not
  posted from spare accounts.
- No incentives (discount/gift/raffle) in exchange for a review or a
  rating. This violates Google policy and can get reviews removed or the
  profile suspended.
- No review gating: never pre-screen ("were you happy?") and send only
  satisfied customers to Google while diverting unhappy ones to a private
  form. Ask everyone the same neutral way.
- No asking employees or family members to review the business.
- No arguing with, threatening, or publicly identifying a reviewer; no
  disclosing their personal/medical/financial details in a reply.
- A suspected fake/competitor review is flagged through the platform's
  own report flow with evidence — never "balanced" with a fake positive.

Before any review request, run the gate:

```bash
python3 scripts/review_engine.py check-request --consent [--days-since-last N] \
  [--channel whatsapp|sms|email|in_person|qr] [--incentive] \
  [--satisfied-only] [--employee-or-family]  # pass the flags honestly
# exit 0 = allow, exit 3 = block (reasons printed)
```

## The request flow (ethical, one ask)

1. Trigger on a completed, real service. Ask once, shortly after, through
   a channel the customer already consented to (WhatsApp/SMS/email), or
   passively (QR code at the counter/receipt — passive channels
   `qr`/`in_person` need no consent record; direct messages always do.
   For QR campaigns record the campaign, not people).
2. Neutral Hebrew wording (`templates/request-he.md`): thank, ask for an
   honest review, direct link, one line. Never mention a desired star
   rating. Never send a reminder more than once, and never re-ask the
   same customer within 90 days (gate enforces the cap).
3. Record every request in the ledger with its outcome. Conversion is
   reported with its denominator — "3 reviews from 40 requests (7.5%)",
   never a bare percentage on a tiny sample.

## The response SLA

- Every review gets a reply. Negative (1–2★): reply within 48 hours —
  the report exits 3 and lists `overdue_negative_ids` until handled.
- Reply structure (`templates/response-negative-he.md`): thank by first
  name only if the reviewer published it, acknowledge the specific issue
  without admitting unverified facts, state the concrete fix/step, move
  the conversation offline (one contact channel), sign with a role.
- Positive (4–5★): short, specific, varied — name what they praised.
  Identical copy-paste replies look automated and devalue the profile
  (`templates/response-positive-he.md` has rotating frames).
- 3★ is a gift: it usually names the exact friction. Reply like a
  negative, fix like a product bug.
- Drafts are prepared for the owner; publishing a reply to a negative
  review needs the owner's approval of the exact text. Positive replies
  may be pre-approved as a batch.

## Themes, not vibes

Tag every review with short theme slugs (`waiting_time`, `price`,
`service`, `cleanliness`, `parking`, `communication`...). Monthly:
`review_engine.py report <ledger> --month YYYY-MM` shows top themes and negative themes. A theme
appearing in 3+ negative reviews in a month becomes an operations fix
with an owner and a date — that fix, reported back, is the real product.
Never promise a rating target ("we'll get you to 4.8"); promise the
process: ask rate, response SLA, theme fixes.

## Ledger and privacy

One private JSON ledger per business (schema in `docs/protocol.md`,
fictional example in `examples/ledger.example.json`). IDs are internal
slugs; the validator rejects phone/email/name/address/secret-like fields
without echoing values. Reviewer names and review text stay on the
platform — the ledger stores rating, date, source, themes, status only.
A real ledger never goes to Git.

## Monthly report (honest denominators)

`templates/monthly-report-he.md`: reviews count, average with count
("4.6 over 23 reviews"), distribution, response rate, overdue negatives,
request conversion with denominator, top negative theme + fix taken.
Under 10 reviews the tool flags `small_sample_warning` — say so plainly
instead of celebrating or panicking over one review.
